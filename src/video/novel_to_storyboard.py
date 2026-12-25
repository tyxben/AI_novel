"""小说章节 → 交互式推文漫剧分镜桥接引擎。

核心职责：
1. 从 ``novel.json`` 提取本章出场角色的**定妆视觉锚点**（``CharacterVisualAnchor``），
   自动注入每个出场镜头的 ``visual_prompt``，确保跨镜不换脸、不串服。
2. 支持 LLM 智能分镜与高质量确定性规则切分（优先抓取开篇氛围、高冲突对白/动作段、章末钩子段），
   并对每镜调用 ``route_shot_motion_with_d1`` 自动决策 ``static_ken_burns`` / ``ai_video``。
3. 支持分镜 JSON 持久化（``{novel_dir}/storyboards/chapter_{num:03d}.json``）、单镜重绘抽卡、
   自动触发 d1-2B 免费多模态视觉质检，以及导出推文视频脚本供后台任务队列渲染。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, Field

from src.video.d1_vision_qc import (
    _MOTION_ACTION_RE,
    evaluate_frame_with_d1,
    load_default_decision_gate,
    route_shot_motion_with_d1,
)

log = logging.getLogger("video.novel_to_storyboard")


# ---------------------------------------------------------------------------
# Pydantic Data Models
# ---------------------------------------------------------------------------


class CharacterVisualAnchor(BaseModel):
    """跨镜角色定妆锚点（固定外貌、服饰与标志物品，防 AI 抽卡换脸）。"""

    name: str
    appearance_prompt: str
    role: str = ""
    reference_image: str | None = None


class StoryboardShot(BaseModel):
    """单个漫剧分镜定义。"""

    shot_id: int
    narration: str
    visual_prompt: str
    camera: str
    characters_in_shot: list[str] = Field(default_factory=list)
    asset_mode: Literal["static_ken_burns", "ai_video"] = "static_ken_burns"
    motion_reason: str = ""
    duration_sec: float = 4.0
    image_path: str | None = None
    i2v_clip_path: str | None = None
    i2v_cache_key: str | None = None
    used_reference_image: str | None = None
    reference_character: str | None = None
    qc_score: float | None = None
    qc_passed: bool | None = None
    qc_feedback: str = ""


class ChapterStoryboard(BaseModel):
    """整章推文漫剧分镜表。"""

    novel_id: str
    chapter_number: int
    title: str
    style: str
    aspect_ratio: str = "9:16"
    character_anchors: list[CharacterVisualAnchor] = Field(default_factory=list)
    shots: list[StoryboardShot] = Field(default_factory=list)
    video_path: str | None = None


# ---------------------------------------------------------------------------
# Character Anchor Extraction
# ---------------------------------------------------------------------------


def _format_appearance(char_data: dict[str, Any]) -> str:
    """将 novel.json 中的角色基础属性与 appearance 结构化字段拼装为稳定视觉描述。"""
    parts: list[str] = []

    gender = str(char_data.get("gender") or "").strip()
    age = char_data.get("age")
    if gender:
        parts.append(f"{gender}性" if gender in ("男", "女") else gender)
    if age is not None and str(age).strip() != "":
        age_str = str(age).strip()
        parts.append(age_str if age_str.endswith("岁") else f"{age_str}岁")

    appearance = char_data.get("appearance")
    if isinstance(appearance, str):
        cleaned = appearance.strip()
        if cleaned:
            parts.append(cleaned)
    elif isinstance(appearance, dict):
        # 兼容 Appearance Pydantic 模型字段与扩展字段
        field_order = [
            ("height", "身高"),
            ("build", "体型"),
            ("hair", "发型"),
            ("eyes", "眼眸"),
            ("face", "面容"),
            ("clothing_style", "服饰"),
            ("clothing", "服饰"),
            ("accessories", "配饰"),
            ("weapon", "兵器"),
            ("signature_item", "标志物品"),
            ("description", ""),
        ]
        seen_vals: set[str] = set()
        for key, label in field_order:
            val = appearance.get(key)
            if isinstance(val, str):
                v = val.strip()
                if v and v not in seen_vals:
                    seen_vals.add(v)
                    parts.append(f"{label}{v}" if label and not v.startswith(label) else v)
            elif isinstance(val, list):
                items = [str(x).strip() for x in val if str(x).strip()]
                if items:
                    joined = "、".join(items)
                    if joined not in seen_vals:
                        seen_vals.add(joined)
                        parts.append(f"{label}{joined}" if label else joined)

        distinctive = appearance.get("distinctive_features") or appearance.get("features")
        if isinstance(distinctive, list):
            feats = [str(x).strip() for x in distinctive if str(x).strip()]
            if feats:
                parts.append(f"标志特征：{'、'.join(feats)}")
        elif isinstance(distinctive, str) and distinctive.strip():
            parts.append(f"标志特征：{distinctive.strip()}")

    # 若未填写外貌，回退到职业/角色定位，确保定妆锚点非空
    if len(parts) <= 2:
        occupation = str(char_data.get("occupation") or "").strip()
        role = str(char_data.get("role") or "").strip()
        for extra in (occupation, role):
            if extra and extra not in parts:
                parts.append(extra)

    return "，".join(parts) if parts else "东方古风写实人物造型"


def _collect_character_aliases(novel_data: dict[str, Any]) -> dict[str, list[str]]:
    """返回 {canonical_name: [canonical_name, alias1, ...]} 映射。"""
    result: dict[str, list[str]] = {}
    for ch in novel_data.get("characters") or []:
        if not isinstance(ch, dict):
            continue
        name = str(ch.get("name") or "").strip()
        if not name:
            continue
        terms = [name]
        raw_alias = ch.get("alias") or ch.get("aliases") or []
        if isinstance(raw_alias, str):
            raw_alias = [raw_alias]
        if isinstance(raw_alias, list):
            for a in raw_alias:
                a_str = str(a).strip()
                if a_str and len(a_str) >= 2 and a_str not in terms:
                    terms.append(a_str)
        result[name] = terms
    return result


def build_character_anchors(
    novel_data: dict[str, Any],
    chapter_text: str,
) -> list[CharacterVisualAnchor]:
    """从 ``novel.json`` 的 ``characters`` 筛出本章出场的核心角色并生成定妆锚点。"""
    text = chapter_text or ""
    characters = novel_data.get("characters") or []
    if not isinstance(characters, list) or not characters:
        return []

    scored: list[tuple[int, int, CharacterVisualAnchor]] = []
    seen_names: set[str] = set()

    for ch in characters:
        if not isinstance(ch, dict):
            continue
        name = str(ch.get("name") or "").strip()
        if not name or name in seen_names:
            continue

        terms = [name]
        raw_alias = ch.get("alias") or ch.get("aliases") or []
        if isinstance(raw_alias, str):
            raw_alias = [raw_alias]
        if isinstance(raw_alias, list):
            for a in raw_alias:
                a_str = str(a).strip()
                if a_str and len(a_str) >= 2 and a_str not in terms:
                    terms.append(a_str)

        mentions = sum(text.count(t) for t in terms)
        if mentions <= 0:
            continue

        seen_names.add(name)
        role = str(ch.get("role") or "").strip()
        is_protagonist = 1 if any(k in role for k in ("主角", "男主", "女主", "主人公")) else 0
        anchor = CharacterVisualAnchor(
            name=name,
            appearance_prompt=_format_appearance(ch),
            role=role,
        )
        scored.append((mentions, is_protagonist, anchor))

    scored.sort(key=lambda item: (-item[0], -item[1], item[2].name))
    return [item[2] for item in scored]


# ---------------------------------------------------------------------------
# Persistence Helpers
# ---------------------------------------------------------------------------


def _storyboards_dir(novel_dir: Path) -> Path:
    return Path(novel_dir) / "storyboards"


def storyboard_json_path(novel_dir: Path, chapter_num: int) -> Path:
    return _storyboards_dir(novel_dir) / f"chapter_{chapter_num:03d}.json"


def storyboard_shot_image_path(novel_dir: Path, chapter_num: int, shot_id: int) -> Path:
    return _storyboards_dir(novel_dir) / f"chapter_{chapter_num:03d}_shot_{shot_id:02d}.png"


def storyboard_script_path(novel_dir: Path, chapter_num: int) -> Path:
    return _storyboards_dir(novel_dir) / f"chapter_{chapter_num:03d}_script.txt"


def resolve_safe_shot_image_path(
    image_path: str | None,
    novel_dir: Path,
) -> Path | None:
    """安全解析分镜图路径：相对路径按 ``novel_dir/storyboards`` 解析，强制限制在受控目录内。"""
    if image_path is None:
        return None
    raw = str(image_path).strip()
    if not raw:
        return None

    sb_root = _storyboards_dir(novel_dir).resolve()
    cand = Path(raw).expanduser()
    try:
        resolved = cand.resolve() if cand.is_absolute() else (sb_root / cand).resolve()
    except Exception as exc:
        raise ValueError(f"非法的分镜图片路径: {image_path!r}") from exc

    if not resolved.is_relative_to(sb_root) or resolved == sb_root:
        raise ValueError(f"分镜图片路径越权，必须位于 storyboards 目录内: {image_path!r}")
    return resolved


_ALLOWED_I2V_CLIP_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".webm"})


def resolve_safe_shot_clip_path(
    clip_path: str | None,
    novel_dir: Path,
) -> Path | None:
    """安全解析单镜 I2V 缓存视频路径：支持相对 ``storyboards/...`` 或文件名，强制限制在受控目录内且为合法视频后缀。"""
    if clip_path is None:
        return None
    raw = str(clip_path).strip()
    if not raw:
        return None

    novel_root = Path(novel_dir).resolve()
    sb_root = _storyboards_dir(novel_root).resolve()
    cand = Path(raw).expanduser()
    try:
        if cand.is_absolute():
            resolved = cand.resolve()
        elif cand.parts and cand.parts[0] == "storyboards":
            resolved = (novel_root / cand).resolve()
        else:
            resolved = (sb_root / cand).resolve()
    except Exception as exc:
        raise ValueError(f"非法的分镜 I2V 视频路径: {clip_path!r}") from exc

    if not resolved.is_relative_to(sb_root) or resolved == sb_root:
        raise ValueError(
            f"分镜 I2V 视频路径越权，必须位于 storyboards 目录内: {clip_path!r}"
        )
    if resolved.suffix.lower() not in _ALLOWED_I2V_CLIP_EXTENSIONS:
        raise ValueError(
            f"不支持的分镜 I2V 视频格式 {resolved.suffix!r}，仅允许 .mp4/.mov/.webm"
        )
    return resolved


def _atomic_write_utf8(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)
            tf.write(content)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def save_storyboard(novel_dir: Path, storyboard: ChapterStoryboard) -> Path:
    """原子持久化分镜表到 ``{novel_dir}/storyboards/chapter_{num:03d}.json``。"""
    path = storyboard_json_path(novel_dir, storyboard.chapter_number)
    _atomic_write_utf8(
        path,
        json.dumps(storyboard.model_dump(), ensure_ascii=False, indent=2),
    )
    return path


def load_storyboard(novel_dir: Path, chapter_num: int) -> ChapterStoryboard | None:
    """读取已保存的章节分镜表；不存在时返回 ``None``。"""
    path = storyboard_json_path(novel_dir, chapter_num)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return ChapterStoryboard.model_validate(data)


def export_storyboard_script(novel_dir: Path, storyboard: ChapterStoryboard) -> Path:
    """将确认后的分镜表旁白拼接导出为推文视频脚本 ``chapter_{num:03d}_script.txt``。"""
    path = storyboard_script_path(novel_dir, storyboard.chapter_number)
    lines = [shot.narration.strip() for shot in storyboard.shots if shot.narration.strip()]
    script_text = "\n\n".join(lines) + ("\n" if lines else "")
    _atomic_write_utf8(path, script_text)
    return path


# ---------------------------------------------------------------------------
# Chapter Loading & Deterministic / LLM Shot Generation
# ---------------------------------------------------------------------------


def _load_novel_and_chapter(
    novel_dir: Path,
    chapter_num: int,
) -> tuple[dict[str, Any], str, str, str]:
    """加载 novel.json 与目标章节，返回 ``(novel_data, title, chapter_text, hook_hint)``。"""
    novel_dir = Path(novel_dir)
    novel_json_path = novel_dir / "novel.json"
    if not novel_json_path.exists():
        raise FileNotFoundError(f"小说项目不存在: {novel_json_path}")

    novel_data = json.loads(novel_json_path.read_text(encoding="utf-8"))
    chapters_dir = novel_dir / "chapters"
    ch_json_path = chapters_dir / f"chapter_{chapter_num:03d}.json"
    ch_txt_path = chapters_dir / f"chapter_{chapter_num:03d}.txt"

    ch_meta: dict[str, Any] = {}
    if ch_json_path.exists():
        try:
            ch_meta = json.loads(ch_json_path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("读取章节元数据失败 %s: %s", ch_json_path, exc)

    chapter_text = ""
    if ch_txt_path.exists():
        chapter_text = ch_txt_path.read_text(encoding="utf-8").strip()
    if not chapter_text and ch_meta:
        chapter_text = str(
            ch_meta.get("full_text")
            or ch_meta.get("text")
            or ch_meta.get("content")
            or ""
        ).strip()

    if not chapter_text:
        raise FileNotFoundError(
            f"第 {chapter_num} 章正文不存在（未找到 {ch_txt_path.name} 或 {ch_json_path.name}）"
        )

    title = str(ch_meta.get("title") or "").strip()
    if not title:
        for ch_out in (novel_data.get("outline") or {}).get("chapters") or []:
            if isinstance(ch_out, dict) and ch_out.get("chapter_number") == chapter_num:
                title = str(ch_out.get("title") or "").strip()
                break
    if not title:
        title = f"第{chapter_num}章"

    hook_hint = ""
    handoff = ch_meta.get("handoff")
    if isinstance(handoff, dict):
        hook_hint = str(
            handoff.get("end_hook")
            or handoff.get("cliffhanger")
            or handoff.get("next_chapter_hook")
            or handoff.get("hook")
            or ""
        ).strip()
    elif isinstance(handoff, str):
        hook_hint = handoff.strip()

    return novel_data, title, chapter_text, hook_hint


def _split_into_candidate_segments(chapter_text: str, min_count: int) -> list[str]:
    """将章节切分为候选段落；若段落少于目标镜数，按句号/叹号/问号细分长段。"""
    paras = [p.strip() for p in re.split(r"\n+", chapter_text.strip()) if p.strip()]
    if len(paras) >= min_count:
        return paras

    expanded: list[str] = []
    for p in paras:
        if len(p) <= 45:
            expanded.append(p)
            continue
        sents = [s.strip() for s in re.split(r"(?<=[。！？!?])", p) if s.strip()]
        if len(sents) <= 1:
            expanded.append(p)
            continue
        buf = ""
        for s in sents:
            if buf and len(buf) + len(s) > 75:
                expanded.append(buf)
                buf = s
            else:
                buf = f"{buf}{s}"
        if buf:
            expanded.append(buf)
    return expanded or paras


def _trim_narration(text: str, max_chars: int = 85) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars]
    for sep in ("。", "！", "？", "”", "，", "；"):
        idx = cut.rfind(sep)
        if idx >= int(max_chars * 0.55):
            return cut[: idx + 1]
    return cut.rstrip("，、；：") + "…"


def _detect_characters_in_text(
    text: str,
    character_anchors: list[CharacterVisualAnchor],
    alias_map: dict[str, list[str]],
) -> list[str]:
    found: list[str] = []
    for anchor in character_anchors:
        terms = alias_map.get(anchor.name, [anchor.name])
        if any(t in text for t in terms):
            found.append(anchor.name)
    return found


def _choose_camera(
    segment: str,
    *,
    shot_index: int,
    total_shots: int,
    characters_in_shot: list[str],
) -> str:
    if shot_index == 0:
        return "远景横移"
    if shot_index == total_shots - 1:
        return "缓推定格"
    if _MOTION_ACTION_RE.search(segment):
        return "低机位仰拍" if shot_index % 2 == 0 else "快速推拉"
    has_dialogue = any(q in segment for q in ("“", "”", "「", "」", '"'))
    if has_dialogue:
        return "双人中近景" if len(characters_in_shot) >= 2 else "特写"
    if len(characters_in_shot) == 1:
        return "人物特写"
    return "中景推进"


def _inject_character_anchors_into_prompt(
    base_prompt: str,
    characters_in_shot: list[str],
    anchor_map: dict[str, CharacterVisualAnchor],
) -> str:
    """确保每个出场角色的定妆锚点都被写入 ``visual_prompt``，防止跨镜换脸。"""
    prompt = base_prompt.strip()
    injected_parts: list[str] = []
    for name in characters_in_shot:
        anchor = anchor_map.get(name)
        if anchor is None:
            continue
        if anchor.appearance_prompt and anchor.appearance_prompt not in prompt:
            injected_parts.append(f"{anchor.name}（{anchor.appearance_prompt}）")
    if injected_parts:
        anchor_clause = "角色定妆：" + "；".join(injected_parts)
        prompt = f"{prompt}，{anchor_clause}" if prompt else anchor_clause
    return prompt


def _build_rule_shots(
    chapter_text: str,
    *,
    target_shots: int,
    style: str,
    hook_hint: str,
    character_anchors: list[CharacterVisualAnchor],
    alias_map: dict[str, list[str]],
) -> list[dict[str, Any]]:
    """高质量确定性规则分镜：锁定开篇氛围 + 中段高冲突/动作/对白切片 + 章末钩子。"""
    segments = _split_into_candidate_segments(chapter_text, target_shots)
    n = len(segments)
    if n == 0:
        return []

    anchor_map = {a.name: a for a in character_anchors}
    hook_tokens = set(re.findall(r"[\u4e00-\u9fff]{2}", hook_hint)) if hook_hint else set()

    if n <= target_shots:
        chosen_indices = list(range(n))
    else:
        chosen_set: set[int] = {0, n - 1}
        need = max(0, target_shots - len(chosen_set))
        if need > 0:
            # 将中段按时间线均匀分为 need 个桶，每个桶选戏剧冲突得分最高的段落
            mid_indices = list(range(1, n - 1))
            scores: dict[int, float] = {}
            for idx in mid_indices:
                seg = segments[idx]
                s = 1.0
                if _MOTION_ACTION_RE.search(seg):
                    s += 3.5
                quote_cnt = seg.count("“") + seg.count("「") + seg.count('"')
                if quote_cnt > 0:
                    s += 2.2 + min(1.0, quote_cnt * 0.3)
                if any(p in seg for p in ("！", "？", "!", "?")):
                    s += 1.5
                chars_here = _detect_characters_in_text(seg, character_anchors, alias_map)
                s += min(2.0, len(chars_here) * 0.8)
                if hook_tokens:
                    overlap = sum(1 for tk in hook_tokens if tk in seg)
                    s += min(2.0, overlap * 0.5)
                if 20 <= len(seg) <= 120:
                    s += 0.6
                scores[idx] = s

            bucket_size = len(mid_indices) / float(need)
            for b in range(need):
                lo = int(b * bucket_size)
                hi = int((b + 1) * bucket_size) if b < need - 1 else len(mid_indices)
                bucket = mid_indices[lo : max(lo + 1, hi)]
                best_idx = max(bucket, key=lambda i: (scores.get(i, 0.0), -i))
                chosen_set.add(best_idx)

            # 若因整数取整导致不足，按得分补足
            if len(chosen_set) < target_shots:
                remaining = [i for i in mid_indices if i not in chosen_set]
                remaining.sort(key=lambda i: (-scores.get(i, 0.0), i))
                for i in remaining[: target_shots - len(chosen_set)]:
                    chosen_set.add(i)

        chosen_indices = sorted(chosen_set)

    raw_shots: list[dict[str, Any]] = []
    total = len(chosen_indices)
    for pos, seg_idx in enumerate(chosen_indices):
        seg = segments[seg_idx]
        narration = _trim_narration(seg, max_chars=85)
        chars_here = _detect_characters_in_text(seg, character_anchors, alias_map)
        camera = _choose_camera(
            seg, shot_index=pos, total_shots=total, characters_in_shot=chars_here
        )

        # 生成画面提示词并注入角色定妆锚点
        scene_desc = _trim_narration(seg, max_chars=70)
        if pos == 0:
            mood = "开篇定场氛围，电影级光影与景深"
        elif pos == total - 1:
            mood = "悬念张力定格，情绪拉满"
        elif _MOTION_ACTION_RE.search(seg):
            mood = "动态张力瞬间，高速运动模糊与粒子特效"
        else:
            mood = "细腻光影层次，竖屏9:16构图"

        base_prompt = f"{style}，{camera}，{mood}，画面表现：{scene_desc}"
        visual_prompt = _inject_character_anchors_into_prompt(
            base_prompt, chars_here, anchor_map
        )
        duration = round(max(2.5, min(6.5, len(narration) / 10.0)), 1)
        raw_shots.append({
            "narration": narration,
            "visual_prompt": visual_prompt,
            "camera": camera,
            "characters_in_shot": chars_here,
            "duration_sec": duration,
        })

    return raw_shots


def _extract_json_array(raw_text: str) -> list[dict[str, Any]] | None:
    """从 LLM 输出中稳健提取 JSON 数组或含 shots 字段的 JSON 对象。"""
    text = (raw_text or "").strip()
    if not text:
        return None
    # 剥离 markdown 代码块
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()

    try:
        parsed = json.loads(text)
    except Exception:
        # 尝试截取最外层 [ ... ] 或 { ... }
        arr_start, arr_end = text.find("["), text.rfind("]")
        obj_start, obj_end = text.find("{"), text.rfind("}")
        parsed = None
        if arr_start != -1 and arr_end > arr_start:
            try:
                parsed = json.loads(text[arr_start : arr_end + 1])
            except Exception:
                parsed = None
        if parsed is None and obj_start != -1 and obj_end > obj_start:
            try:
                parsed = json.loads(text[obj_start : obj_end + 1])
            except Exception:
                parsed = None

    if isinstance(parsed, dict) and isinstance(parsed.get("shots"), list):
        parsed = parsed["shots"]
    if isinstance(parsed, list):
        valid = [item for item in parsed if isinstance(item, dict) and item.get("narration")]
        return valid or None
    return None


def _try_llm_shots(
    llm_client: Any,
    *,
    title: str,
    chapter_text: str,
    target_shots: int,
    style: str,
    hook_hint: str,
    character_anchors: list[CharacterVisualAnchor],
    alias_map: dict[str, list[str]],
) -> list[dict[str, Any]] | None:
    """尝试使用外部注入的 llm_client 生成高能分镜切片；失败时返回 None 回退规则引擎。"""
    anchor_lines = "\n".join(
        f"- {a.name}（{a.role or '角色'}）：{a.appearance_prompt}"
        for a in character_anchors
    ) or "（本章无固定角色档案）"

    hook_section = f"\n【章末钩子提示】{hook_hint}" if hook_hint else ""
    user_prompt = (
        f"请将下方小说章节《{title}》改编为 {target_shots} 个竖屏 9:16 推文漫剧分镜。\n"
        f"画面风格：{style}\n"
        f"角色定妆锚点（每镜只要角色出场就必须保留其外貌服饰特征）：\n{anchor_lines}{hook_section}\n\n"
        "请严格输出 JSON 数组，每个元素包含字段："
        "narration(旁白/台词, 20-80字), visual_prompt(画面描述提示词), "
        "camera(景别运镜如 远景横移/中景推进/特写/低机位仰拍), "
        "characters_in_shot(出场角色名列表), duration_sec(时长秒数)。\n\n"
        f"【章节正文】\n{chapter_text[:4500]}"
    )

    try:
        if hasattr(llm_client, "chat"):
            resp = llm_client.chat(
                [
                    {"role": "system", "content": "你是资深竖屏漫剧分镜导演，仅输出合法 JSON。"},
                    {"role": "user", "content": user_prompt},
                ]
            )
            content = resp.content if hasattr(resp, "content") else str(resp)
        elif hasattr(llm_client, "invoke"):
            resp = llm_client.invoke(user_prompt)
            content = resp.content if hasattr(resp, "content") else str(resp)
        elif callable(llm_client):
            resp = llm_client(user_prompt)
            content = resp.content if hasattr(resp, "content") else str(resp)
        else:
            return None
    except Exception as exc:
        log.warning("LLM 分镜生成失败，回退确定性规则切分: %s", exc)
        return None

    items = _extract_json_array(str(content))
    if not items:
        return None

    anchor_map = {a.name: a for a in character_anchors}
    normalized: list[dict[str, Any]] = []
    for item in items[:target_shots]:
        narration = str(item.get("narration") or "").strip()
        raw_vp = str(item.get("visual_prompt") or "").strip()
        camera = str(item.get("camera") or "中景推进").strip()
        raw_chars = item.get("characters_in_shot")
        if isinstance(raw_chars, list):
            chars_here = [str(c).strip() for c in raw_chars if str(c).strip()]
        else:
            chars_here = []
        # 补全在旁白或画面词中出现但 LLM 漏标的角色
        detected = _detect_characters_in_text(
            f"{narration}\n{raw_vp}", character_anchors, alias_map
        )
        for name in detected:
            if name not in chars_here:
                chars_here.append(name)

        base_vp = raw_vp or f"{style}，{camera}，{narration}"
        visual_prompt = _inject_character_anchors_into_prompt(
            base_vp, chars_here, anchor_map
        )
        try:
            duration = float(item.get("duration_sec", 4.0))
        except (TypeError, ValueError):
            duration = 4.0
        duration = round(max(1.5, min(10.0, duration)), 1)

        normalized.append({
            "narration": narration,
            "visual_prompt": visual_prompt,
            "camera": camera,
            "characters_in_shot": chars_here,
            "duration_sec": duration,
        })

    return normalized or None


# ---------------------------------------------------------------------------
# Public Engine Entry Points
# ---------------------------------------------------------------------------


def generate_chapter_storyboard(
    novel_dir: Path,
    chapter_num: int,
    *,
    target_shots: int = 8,
    style: str | None = None,
    decision_gate: Any | None = None,
    llm_client: Any | None = None,
) -> ChapterStoryboard:
    """将指定小说章节转化为交互式漫剧分镜表并持久化到 ``storyboards/``。"""
    novel_dir = Path(novel_dir)
    target_shots = max(1, min(int(target_shots), 24))

    novel_data, title, chapter_text, hook_hint = _load_novel_and_chapter(
        novel_dir, chapter_num
    )
    novel_id = str(
        novel_data.get("novel_id") or novel_data.get("id") or novel_dir.name
    )

    character_anchors = build_character_anchors(novel_data, chapter_text)
    alias_map = _collect_character_aliases(novel_data)

    # Inherit locked visual style, character anchors, and scene anchors from asset_bible.json if present
    explicit_style = (style or "").strip()
    resolved_style = explicit_style or "国风仙侠电影感"
    resolved_aspect_ratio = "9:16"
    matched_scenes: list[Any] = []

    if (novel_dir / "asset_bible.json").is_file():
        try:
            from src.novel.services.asset_bible import load_or_init_asset_bible

            bible = load_or_init_asset_bible(novel_dir, persist_if_new=False)
            if not explicit_style and (bible.visual_style or "").strip():
                resolved_style = bible.visual_style.strip()
            if (bible.aspect_ratio or "").strip():
                resolved_aspect_ratio = bible.aspect_ratio.strip()

            bible_chars = {c.name: c for c in bible.characters if c.name}
            for anchor in character_anchors:
                bc = bible_chars.get(anchor.name)
                if bc is None:
                    continue
                if bc.locked and (bc.appearance_prompt or "").strip():
                    anchor.appearance_prompt = bc.appearance_prompt.strip()
                if bc.reference_image:
                    anchor.reference_image = bc.reference_image

            matched_scenes = [
                sc
                for sc in bible.scenes
                if (sc.name or "").strip()
                and (sc.visual_prompt or "").strip()
                and sc.name.strip() in chapter_text
            ]
        except Exception as exc:
            log.warning("加载资产圣经视觉锚点失败，回退默认分镜配置: %s", exc)

    raw_shots: list[dict[str, Any]] | None = None
    if llm_client is not None:
        raw_shots = _try_llm_shots(
            llm_client,
            title=title,
            chapter_text=chapter_text,
            target_shots=target_shots,
            style=resolved_style,
            hook_hint=hook_hint,
            character_anchors=character_anchors,
            alias_map=alias_map,
        )

    if not raw_shots:
        raw_shots = _build_rule_shots(
            chapter_text,
            target_shots=target_shots,
            style=resolved_style,
            hook_hint=hook_hint,
            character_anchors=character_anchors,
            alias_map=alias_map,
        )

    # Weave matched scene visual anchors from asset_bible into relevant shots
    if matched_scenes and raw_shots:
        any_scene_woven = False
        for item in raw_shots:
            shot_text = f"{item.get('narration', '')}\n{item.get('visual_prompt', '')}"
            for sc in matched_scenes:
                sc_name = sc.name.strip()
                sc_vp = sc.visual_prompt.strip()
                if sc_name in shot_text and sc_vp not in item["visual_prompt"]:
                    item["visual_prompt"] = (
                        f"{item['visual_prompt']}，场景锚点：{sc_name}（{sc_vp}）"
                    )
                    any_scene_woven = True
        if not any_scene_woven:
            sc = matched_scenes[0]
            sc_name = sc.name.strip()
            sc_vp = sc.visual_prompt.strip()
            if sc_vp not in raw_shots[0]["visual_prompt"]:
                raw_shots[0]["visual_prompt"] = (
                    f"{raw_shots[0]['visual_prompt']}，场景锚点：{sc_name}（{sc_vp}）"
                )

    shots: list[StoryboardShot] = []
    for idx, item in enumerate(raw_shots, start=1):
        route = route_shot_motion_with_d1(
            item["narration"],
            item["visual_prompt"],
            decision_gate=decision_gate,
        )
        asset_mode: Literal["static_ken_burns", "ai_video"] = (
            "ai_video" if route["asset_mode"] == "ai_video" else "static_ken_burns"
        )
        shots.append(
            StoryboardShot(
                shot_id=idx,
                narration=item["narration"],
                visual_prompt=item["visual_prompt"],
                camera=item["camera"],
                characters_in_shot=item["characters_in_shot"],
                asset_mode=asset_mode,
                motion_reason=str(route.get("reason") or ""),
                duration_sec=float(item.get("duration_sec", 4.0)),
            )
        )

    storyboard = ChapterStoryboard(
        novel_id=novel_id,
        chapter_number=chapter_num,
        title=title,
        style=resolved_style,
        aspect_ratio=resolved_aspect_ratio,
        character_anchors=character_anchors,
        shots=shots,
    )
    save_storyboard(novel_dir, storyboard)
    return storyboard


def resolve_shot_reference_image(
    sb: ChapterStoryboard,
    shot: StoryboardShot,
    novel_dir: Path,
) -> tuple[Path | None, str | None, str | None]:
    """解析该镜出场角色的首张合法定妆参考图。

    按 ``shot.characters_in_shot`` 顺序依次检查 ``sb.character_anchors``，若锚点尚无参考图
    则回退读取 ``asset_bible.json`` 中对应锁定角色的 ``reference_image``。
    所有候选路径均通过 ``resolve_safe_novel_asset_path(..., must_exist=True)`` 严格校验，
    安全忽略路径穿越或缺失文件。返回 ``(abs_path, rel_path, char_name)``。
    """
    if not shot.characters_in_shot:
        return None, None, None

    novel_path = Path(novel_dir)
    from src.novel.services.asset_bible import (
        load_or_init_asset_bible,
        resolve_safe_novel_asset_path,
        to_novel_rel_path,
    )

    anchor_by_name = {a.name: a for a in (sb.character_anchors or []) if a.name}
    bible_chars: dict[str, Any] | None = None

    def _get_bible_chars() -> dict[str, Any]:
        nonlocal bible_chars
        if bible_chars is None:
            bible_chars = {}
            if (novel_path / "asset_bible.json").is_file():
                try:
                    bible = load_or_init_asset_bible(novel_path, persist_if_new=False)
                    bible_chars = {c.name: c for c in bible.characters if c.name}
                except Exception as exc:
                    log.debug("解析资产圣经角色参考图跳过: %s", exc)
        return bible_chars

    for char_name in shot.characters_in_shot:
        candidates: list[str] = []
        anchor = anchor_by_name.get(char_name)
        if anchor is not None and anchor.reference_image:
            candidates.append(anchor.reference_image)

        bc = _get_bible_chars().get(char_name)
        if bc is not None and bc.locked and bc.reference_image:
            if bc.reference_image not in candidates:
                candidates.append(bc.reference_image)

        for raw_ref in candidates:
            try:
                resolved = resolve_safe_novel_asset_path(
                    raw_ref,
                    novel_path,
                    must_exist=True,
                )
            except (ValueError, FileNotFoundError):
                continue
            if resolved is not None:
                try:
                    rel_path = to_novel_rel_path(resolved, novel_path)
                except ValueError:
                    continue
                return resolved, rel_path, char_name

    return None, None, None


def regenerate_shot_image(
    novel_dir: Path,
    chapter_num: int,
    shot_id: int,
    *,
    custom_prompt: str | None = None,
    image_gen: Any | None = None,
    decision_gate: Any | None = None,
    run_d1_qc: bool = True,
) -> StoryboardShot:
    """重绘指定分镜图片，并在 ``decision_gate`` 可用时自动执行 d1-2B 原生视觉质检。"""
    novel_dir = Path(novel_dir)
    storyboard = load_storyboard(novel_dir, chapter_num)
    if storyboard is None:
        raise FileNotFoundError(f"第 {chapter_num} 章分镜表尚未生成")

    target_shot: StoryboardShot | None = None
    for s in storyboard.shots:
        if s.shot_id == shot_id:
            target_shot = s
            break
    if target_shot is None:
        raise ValueError(f"未找到分镜 shot_id={shot_id}")

    if custom_prompt is not None and custom_prompt.strip():
        target_shot.visual_prompt = custom_prompt.strip()

    gen = image_gen
    if gen is None:
        from src.config_manager import load_config
        from src.imagegen.image_generator import create_image_generator

        cfg = load_config()
        gen = create_image_generator(cfg.get("imagegen", {}))

    ref_abs, ref_rel, ref_char = resolve_shot_reference_image(
        storyboard,
        target_shot,
        novel_dir,
    )

    from src.utils.usage_tracker import usage_context

    used_ref = False
    with usage_context(project_id=storyboard.novel_id):
        if ref_abs is not None and hasattr(gen, "generate_with_reference"):
            img, used_ref = gen.generate_with_reference(
                target_shot.visual_prompt,
                reference_image=ref_abs,
            )
        else:
            img = gen.generate(target_shot.visual_prompt)

    if not isinstance(img, Image.Image):
        raise RuntimeError(f"生图后端未返回有效的 PIL.Image 对象（得到 {type(img).__name__}）")

    out_path = storyboard_shot_image_path(novel_dir, chapter_num, shot_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, format="PNG")
    target_shot.image_path = str(out_path)
    target_shot.used_reference_image = ref_rel if used_ref else None
    target_shot.reference_character = ref_char if used_ref else None

    if run_d1_qc:
        gate = decision_gate if decision_gate is not None else load_default_decision_gate()
        if gate is not None:
            try:
                qc = evaluate_frame_with_d1(
                    out_path,
                    target_shot.visual_prompt,
                    decision_gate=gate,
                )
                target_shot.qc_score = float(qc["score"])
                target_shot.qc_passed = bool(qc["passed"])
                target_shot.qc_feedback = str(qc.get("feedback") or "")
            except Exception as exc:
                log.warning("分镜 shot %d d1 视觉质检异常（保留已生成图片）: %s", shot_id, exc)
                target_shot.qc_feedback = f"d1 质检跳过：{exc}"

    save_storyboard(novel_dir, storyboard)
    return target_shot


__all__ = [
    "ChapterStoryboard",
    "CharacterVisualAnchor",
    "StoryboardShot",
    "build_character_anchors",
    "export_storyboard_script",
    "generate_chapter_storyboard",
    "load_storyboard",
    "regenerate_shot_image",
    "resolve_safe_shot_clip_path",
    "resolve_safe_shot_image_path",
    "resolve_shot_reference_image",
    "save_storyboard",
    "storyboard_json_path",
    "storyboard_script_path",
    "storyboard_shot_image_path",
]
