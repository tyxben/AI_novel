"""Unified continuity brief aggregation layer.

Aggregates data from existing but disconnected components into a single
``continuity_brief`` dict that is injected into the Writer's prompt before
each chapter generation.  Every data source is optional -- the service
degrades gracefully when components are absent.

Example::

    svc = ContinuityService(db=structured_db, obligation_tracker=tracker)
    brief = svc.generate_brief(
        chapter_number=12,
        chapters=state["chapters"],
        chapter_brief=outline.chapter_brief,
        story_arcs=arcs,
        characters=character_profiles,
    )
    prompt_block = svc.format_for_prompt(brief)
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.novel.services.obligation_tracker import ObligationTracker
    from src.novel.storage.structured_db import StructuredDB

log = logging.getLogger("novel.services.continuity")

# Tail length used when extracting continuation hooks from previous chapter text
_TAIL_CHARS = 1500

# Patterns that signal an unresolved hook at chapter end (Chinese fiction).
# All use non-capturing groups so finditer().group() returns the full match.
_HOOK_PATTERNS: list[re.Pattern[str]] = [
    # Question / exclamation at or near end of a sentence
    re.compile(r"[^。？！\n]{4,}[？?！!]"),
    # Decision / plan verbs followed by content
    re.compile(r"[^。！？\n]{0,15}(?:决定|打算|答应|准备|计划|承诺|约好|商定)[^。！？\n]{2,30}"),
    # Sudden events
    re.compile(r"[^。！？\n]{0,10}(?:突然|忽然|猛然|骤然|陡然)[^。！？\n]{2,30}"),
    # Departure verbs
    re.compile(r"[^。！？\n]{0,15}(?:离开|出发|赶往|动身|启程|前往)[^。！？\n]{2,20}"),
    # Trailing ellipsis (Chinese or ASCII)
    re.compile(r"[^。！？\n]{2,20}[\u2026\u22ef]{2,}"),
    # Temporal anchors (time markers signaling upcoming events)
    re.compile(r"[^。！？\n]{0,10}(?:明天|今晚|子时|午时|傍晚|天亮|次日|三日后|明早|入夜)[^。！？\n]{2,20}"),
    # Pending/upcoming actions
    re.compile(r"[^。！？\n]{0,10}(?:准备|即将|打算|要去|将要|等到|一到)[^。！？\n]{2,20}"),
    # Mysterious/suspense endings (someone appearing, something discovered)
    re.compile(r"[^。！？\n]{0,15}(?:一个人|一道身影|一个声音|一个熟人|有人|来人)[^。！？\n]{2,20}"),
    # Unfinished movement/location change
    re.compile(r"[^。！？\n]{0,10}(?:走向|朝着|赶往|奔向|冲向|跑向)[^。！？\n]{2,20}"),
]


class ContinuityService:
    """Aggregates existing narrative tracking components into a unified continuity brief."""

    def __init__(
        self,
        db: "StructuredDB | None" = None,
        obligation_tracker: "ObligationTracker | None" = None,
        knowledge_graph: Any = None,
    ) -> None:
        self.db = db
        self.obligation_tracker = obligation_tracker
        self.knowledge_graph = knowledge_graph

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def generate_brief(
        self,
        chapter_number: int,
        chapters: list[dict] | None = None,
        chapter_brief: dict | None = None,
        story_arcs: list[dict] | None = None,
        characters: list | None = None,
        protagonist_names: list[str] | None = None,
        style_bible: dict | None = None,
        current_volume: int | None = None,
        novel_data: dict | None = None,
    ) -> dict[str, Any]:
        """Generate a unified continuity brief for the given chapter.

        Every parameter except *chapter_number* is optional.  Missing data
        simply results in the corresponding section being left empty.

        Args:
            chapter_number: The upcoming chapter to generate.
            chapters: List of previous chapter dicts (each with at least
                ``chapter_number``, ``title``, ``full_text``).
            chapter_brief: The ``chapter_brief`` dict from the current
                chapter's ``ChapterOutline`` (optional fields: main_conflict,
                payoff, character_arc_step, foreshadowing_plant,
                foreshadowing_collect, end_hook_type).
            story_arcs: List of story arc dicts (each with at least
                ``arc_id``, ``name``, ``chapters``, ``phase``, ``status``).
            characters: List of ``CharacterProfile`` (Pydantic models or
                plain dicts with ``character_id``, ``name``, ``status``).
            style_bible: Style bible dict (from novel.json, optional).
            current_volume: Current volume number (for volume_overrides).
            novel_data: Full novel.json dict (optional).  When provided,
                volume progress (milestone tracking) is extracted and
                included in the brief.

        Returns:
            A continuity brief dict ready for ``format_for_prompt()``.
        """
        brief: dict[str, Any] = {
            "chapter_number": chapter_number,
            "must_continue": [],
            "open_threads": [],
            "character_states": [],
            "active_arcs": [],
            "forbidden_breaks": [],
            "recommended_payoffs": [],
            "style_brief": None,
            "volume_progress": {},
        }

        # Auto-derive protagonist names from characters if not provided
        if protagonist_names is None:
            protagonist_names = self._extract_protagonist_names(characters or [])

        self._extract_continuation_hooks(brief, chapters or [], chapter_number)
        self._extract_open_threads(brief, chapter_number)
        self._extract_character_states(brief, chapter_number, characters)
        self._extract_active_arcs(brief, chapter_number, story_arcs)
        self._extract_dead_characters(brief, chapters or [], chapter_number, protagonist_names)
        self._derive_forbidden_breaks(brief)
        self._extract_recommended_payoffs(brief, chapter_brief, chapter_number)

        # Inject style bible (Intervention D)
        if style_bible:
            brief["style_brief"] = self._extract_style_brief(style_bible, current_volume)

        # Volume progress (Intervention A: milestone tracking)
        if novel_data:
            self._extract_volume_progress(brief, chapter_number, novel_data)

        # Active entities (P0: Entity Registry)
        self._extract_active_entities(brief, chapter_number)

        # Pending / forgotten foreshadowings (P1: Foreshadowing Graph)
        self._extract_pending_foreshadowings(brief, chapter_number)

        return brief

    def format_for_prompt(self, brief: dict[str, Any]) -> str:
        """Format the brief into a readable Chinese prompt block for Writer injection.

        Returns an empty string when there is nothing meaningful to inject.
        """
        sections: list[str] = []

        ch = brief.get("chapter_number", "?")
        sections.append(f"## 第{ch}章 连续性摘要\n")

        # must_continue
        items = brief.get("must_continue", [])
        if items:
            sections.append("### 必须延续（上章遗留）")
            for item in items:
                sections.append(f"- {item}")
            sections.append("")

        # 注：禁止再把上章末尾生原文（previous_ending）注入 continuity_brief：
        # 1) continuity_brief 会被 Writer 注入全部场景，直接诱发跨章与章内复读；
        # 2) 上章精准衔接现由结构化场记板 ChapterHandoff（第三人称客观状态）承载。

        # open_threads
        items = brief.get("open_threads", [])
        if items:
            sections.append("### 未解决的叙事线")
            for item in items:
                sections.append(f"- {item}")
            sections.append("")

        # character_states
        chars = brief.get("character_states", [])
        if chars:
            sections.append("### 角色当前状态")
            for c in chars:
                parts = [c.get("name", "?")]
                if c.get("location"):
                    parts.append(f"位置: {c['location']}")
                if c.get("status"):
                    parts.append(f"状态: {c['status']}")
                if c.get("goal"):
                    parts.append(f"目标: {c['goal']}")
                sections.append(f"- {'，'.join(parts)}")
            sections.append("")

        # active_arcs
        arcs = brief.get("active_arcs", [])
        if arcs:
            sections.append("### 活跃故事弧线")
            for a in arcs:
                name = a.get("arc_name", "?")
                phase = a.get("phase", "?")
                remaining = a.get("chapters_remaining")
                rem_str = f"，剩余{remaining}章" if remaining is not None else ""
                sections.append(f"- {name}（阶段: {phase}{rem_str}）")
            sections.append("")

        # forbidden_breaks
        items = brief.get("forbidden_breaks", [])
        if items:
            sections.append("### 禁止违反")
            for item in items:
                sections.append(f"- {item}")
            sections.append("")

        # recommended_payoffs
        items = brief.get("recommended_payoffs", [])
        if items:
            sections.append("### 推荐推进")
            for item in items:
                sections.append(f"- {item}")
            sections.append("")

        # Style anchoring section (Intervention D — VoiceBible 完整渲染)
        style_brief = brief.get("style_brief")
        if style_brief:
            sections.append("### 风格锚定要求（叙事声音）\n")
            voice_desc = style_brief.get("voice_description", "")
            if voice_desc:
                sections.append(f"**核心语感**：{voice_desc}")
            pov = style_brief.get("narrative_pov", "")
            if pov:
                sections.append(f"**叙述视角**：{pov}")
            reg = style_brief.get("register_style", "")
            if reg:
                sections.append(f"**语域要求**：{reg}")
            dlg = style_brief.get("dialogue_style", "")
            if dlg:
                sections.append(f"**对话质感**：{dlg}")

            targets = style_brief.get("quantitative_targets", {})
            if targets:
                sections.append("**节奏参考**：")
            if "avg_sentence_length" in targets:
                r = targets["avg_sentence_length"]
                sections.append(f"- 句长：{r[0]:.0f}-{r[1]:.0f} 字")
            if "dialogue_ratio" in targets:
                r = targets["dialogue_ratio"]
                sections.append(f"- 对话占比：{r[0]*100:.0f}%-{r[1]*100:.0f}%")
            if "sensory_density" in targets:
                r = targets["sensory_density"]
                sections.append(f"- 感官描写密度：约 {r[0]:.1f}-{r[1]:.1f} 次/千字")

            exemplars = style_brief.get("exemplar_paragraphs", [])
            if exemplars:
                sections.append("\n**风格示范**（请参考以下段落的节奏和语感）：")
                # Show at most 2, rotate by chapter number to vary
                ch_num = brief.get("chapter_number", 1)
                start_idx = (ch_num - 1) % max(len(exemplars), 1)
                for i in range(min(2, len(exemplars))):
                    idx = (start_idx + i) % len(exemplars)
                    sections.append(f"\n示范 {i + 1}：\n{exemplars[idx]}\n")

            anti = style_brief.get("anti_patterns", [])
            if anti:
                sections.append("**禁止模式**：")
                for pattern in anti[:5]:
                    sections.append(f"- {pattern}")
                sections.append("")

        # Volume progress (Intervention A)
        vp = brief.get("volume_progress", {})
        if vp:
            sections.append("### 当前卷进度摘要")
            vol = vp.get("current_volume", {})
            total_ch = vp.get("chapters_consumed", 0) + vp.get("chapters_remaining", 0)
            sections.append(
                f"- 卷：第 {vol.get('number', '?')} 卷"
                f"「{vol.get('title', '?')}」"
                f"（已用 {vp.get('chapters_consumed', 0)}/{total_ch} 章，"
                f"剩余 {vp.get('chapters_remaining', 0)} 章）"
            )

            completed = vp.get("milestones_completed", [])
            if completed:
                sections.append(
                    f"- 已完成里程碑：{'、'.join(completed)}"
                )

            pending = vp.get("milestones_pending", [])
            if pending:
                display = ", ".join(pending[:3])
                if len(pending) > 3:
                    display += "..."
                sections.append(f"- 待完成里程碑：{display}")

            overdue = vp.get("milestones_overdue", [])
            if overdue:
                sections.append(f"- **逾期里程碑**：{', '.join(overdue)}")

            health = vp.get("progress_health", "")
            health_text = {
                "on_track": "进度正常",
                "behind_schedule": "进度落后，需加速推进",
                "critical": "有逾期里程碑，本章必须推进",
            }.get(health, "")
            if health_text:
                sections.append(f"- 进度状态：{health_text}")

            sections.append("")

        # Active entities (P0: Entity Registry)
        active_entities = brief.get("active_entities", {})
        if active_entities:
            sections.append("### 活跃实体（近期出现）")
            for etype, names in active_entities.items():
                sections.append(f"- {etype}: {', '.join(names[:10])}")
            sections.append("")

        # Forgotten foreshadowings (P1: Foreshadowing Graph)
        forgotten = brief.get("forgotten_foreshadowings", [])
        if forgotten:
            sections.append("### ⚠️ 即将遗忘的伏笔（必须本章提及或回收）")
            for f in forgotten:
                sections.append(
                    f"- 第{f['planted_chapter']}章埋设: {f['content']} "
                    f"(已 {f['chapters_since_plant']} 章未提及)"
                )
            sections.append("")

        # Pending foreshadowings (P1: Foreshadowing Graph)
        pending_fs = brief.get("pending_foreshadowings", [])
        if pending_fs:
            sections.append("### 待回收伏笔")
            for f in pending_fs:
                target = f"→ 第{f['target_chapter']}章" if f.get("target_chapter", -1) > 0 else ""
                sections.append(
                    f"- 第{f['planted_chapter']}章: {f['content']} {target}"
                )
            sections.append("")

        # If only the header was added, return empty
        if len(sections) <= 1:
            return ""

        return "\n".join(sections)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_style_brief(
        style_bible: dict, current_volume: int | None
    ) -> dict[str, Any]:
        """Extract style brief from the style bible for prompt injection.

        Applies volume-level overrides when *current_volume* matches a key
        in ``style_bible["volume_overrides"]``.
        """
        targets = dict(style_bible.get("quantitative_targets", {}))

        # Apply volume overrides
        if current_volume and style_bible.get("volume_overrides"):
            overrides = style_bible["volume_overrides"].get(
                str(current_volume), {}
            )
            targets.update(overrides)

        return {
            "quantitative_targets": targets,
            "voice_description": style_bible.get("voice_description", ""),
            "narrative_pov": style_bible.get("narrative_pov", ""),
            "register_style": style_bible.get("register_style", ""),
            "dialogue_style": style_bible.get("dialogue_style", ""),
            "exemplar_paragraphs": style_bible.get("exemplar_paragraphs", []),
            "anti_patterns": style_bible.get("anti_patterns", []),
        }

    def _extract_continuation_hooks(
        self,
        brief: dict[str, Any],
        chapters: list[dict],
        chapter_number: int,
    ) -> None:
        """Extract must-continue items from the previous chapter's ending."""
        if not chapters:
            return

        # Find the previous chapter (chapter_number - 1)
        prev_chapter = None
        for ch in chapters:
            ch_num = ch.get("chapter_number", 0)
            if ch_num == chapter_number - 1:
                prev_chapter = ch
                break

        if prev_chapter is None:
            return

        # Scan the tail of the previous chapter text for hook patterns
        full_text = prev_chapter.get("full_text", "")
        if full_text:
            tail = full_text[-_TAIL_CHARS:]
            for pattern in _HOOK_PATTERNS:
                for m in pattern.finditer(tail):
                    cleaned = m.group().strip()
                    if cleaned and len(cleaned) > 4:
                        brief["must_continue"].append(cleaned)

            # Deduplicate while preserving order
            seen: set[str] = set()
            deduped: list[str] = []
            for item in brief["must_continue"]:
                if item not in seen:
                    seen.add(item)
                    deduped.append(item)
            brief["must_continue"] = deduped[:5]  # Cap at 5

            # Always include the last 2-3 sentences verbatim as "ending_text"
            # This is critical for the Writer to know exactly where to pick up
            sentences = [s.strip() for s in re.split(r'[。！？\n]', full_text) if s.strip()]
            if sentences:
                last_sentences = '。'.join(sentences[-3:]) + '。'
                brief["previous_ending"] = last_sentences

        # Also check the *previous* chapter's outline chapter_brief for end_hook_type
        prev_outline = prev_chapter.get("outline")
        if prev_outline:
            # outline may be a Pydantic model or a dict
            if hasattr(prev_outline, "chapter_brief"):
                prev_brief = prev_outline.chapter_brief
            elif isinstance(prev_outline, dict):
                prev_brief = prev_outline.get("chapter_brief", {})
            else:
                prev_brief = {}

            if isinstance(prev_brief, dict):
                hook_type = prev_brief.get("end_hook_type")
                if hook_type:
                    brief["must_continue"].insert(
                        0,
                        f"上一章结尾钩子类型：{hook_type}，本章需要衔接",
                    )

    def _extract_open_threads(
        self,
        brief: dict[str, Any],
        chapter_number: int,
    ) -> None:
        """Get unresolved debts from the obligation tracker."""
        if self.obligation_tracker is None:
            return

        try:
            debts = self.obligation_tracker.get_debts_for_chapter(chapter_number)
        except Exception:
            log.warning("获取叙事债务失败", exc_info=True)
            return

        for debt in debts:
            desc = debt.get("description", "")
            source = debt.get("source_chapter", "?")
            urgency = debt.get("urgency_level", "normal")
            brief["open_threads"].append(
                f"{desc} (来源: 第{source}章, 紧急度: {urgency})"
            )

    def _extract_character_states(
        self,
        brief: dict[str, Any],
        chapter_number: int,
        characters: list | None,
    ) -> None:
        """Get latest character states from StructuredDB or character profiles."""
        if characters is None:
            characters = []

        for char in characters:
            # Support both Pydantic models and plain dicts
            if hasattr(char, "character_id"):
                char_id = char.character_id
                char_name = char.name
                char_status = getattr(char, "status", "active")
            elif isinstance(char, dict):
                char_id = char.get("character_id", "")
                char_name = char.get("name", "?")
                char_status = char.get("status", "active")
            else:
                continue

            entry: dict[str, Any] = {"name": char_name}

            # Try to get rich state from DB
            db_state = None
            if self.db is not None:
                try:
                    db_state = self.db.get_character_state(char_id)
                except Exception:
                    log.debug("查询角色状态失败: %s", char_id, exc_info=True)

            if db_state:
                # Only use DB values when they are non-empty; otherwise
                # fall through to profile-based defaults.
                entry["location"] = db_state.get("location", "") or ""
                entry["status"] = db_state.get("health", "") or char_status
                entry["goal"] = db_state.get("emotional_state", "") or ""
                entry["power_level"] = db_state.get("power_level", "") or ""
            else:
                # Fallback: derive from character profile
                entry["location"] = ""
                entry["status"] = char_status
                entry["goal"] = ""

            brief["character_states"].append(entry)

    def _extract_active_arcs(
        self,
        brief: dict[str, Any],
        chapter_number: int,
        story_arcs: list[dict] | None,
    ) -> None:
        """Filter story arcs that are currently active."""
        if not story_arcs:
            return

        for arc in story_arcs:
            status = arc.get("status", "")
            # Accept active, in_progress, planning arcs
            if status in ("completed", "abandoned"):
                continue

            chapters_raw = arc.get("chapters", [])
            # chapters may be a JSON string or a list
            if isinstance(chapters_raw, str):
                try:
                    chapters_list = json.loads(chapters_raw)
                except (json.JSONDecodeError, TypeError):
                    chapters_list = []
            else:
                chapters_list = chapters_raw

            if not chapters_list:
                continue

            # Check if the current chapter falls within or ahead of the arc range
            arc_start = min(chapters_list) if chapters_list else 0
            arc_end = max(chapters_list) if chapters_list else 0

            if chapter_number > arc_end:
                # Arc is in the past
                continue

            remaining = max(0, arc_end - chapter_number + 1)
            brief["active_arcs"].append({
                "arc_name": arc.get("name", "?"),
                "phase": arc.get("phase", "?"),
                "chapters_remaining": remaining,
            })

    def _derive_forbidden_breaks(self, brief: dict[str, Any]) -> None:
        """Derive hard continuity rules from character states and open threads."""
        # Location-based rules
        for char in brief.get("character_states", []):
            name = char.get("name", "")
            location = char.get("location", "")
            status = char.get("status", "")

            if location:
                brief["forbidden_breaks"].append(
                    f"{name}当前在{location}，不可无故出现在其他地点"
                )

            if status in ("deceased", "已死"):
                brief["forbidden_breaks"].append(
                    f"{name}已死亡，不能在本章出现（除非有合理解释如回忆/幻觉）"
                )
            elif status in ("absent", "离队", "离开"):
                brief["forbidden_breaks"].append(
                    f"{name}已离队/离开，不能无解释回归"
                )
            elif status and "伤" in status:
                brief["forbidden_breaks"].append(
                    f"{name}当前状态为{status}，不应有超出合理范围的行动表现"
                )

    @staticmethod
    def _extract_protagonist_names(characters: list) -> list[str]:
        """Extract protagonist/main character names from character list.

        A character is considered protagonist if:
        - role contains '主角' / 'protagonist' / 'main', OR
        - it's the first character in the list (fallback)
        """
        names: list[str] = []
        for c in characters or []:
            if isinstance(c, dict):
                role = str(c.get("role", "")).lower()
                name = c.get("name", "")
            else:
                role = str(getattr(c, "role", "")).lower()
                name = getattr(c, "name", "")
            if not name:
                continue
            if any(k in role for k in ("主角", "protagonist", "main", "主人公")):
                names.append(name)
        # Fallback: first character if no protagonist marked
        if not names and characters:
            first = characters[0]
            first_name = first.get("name", "") if isinstance(first, dict) else getattr(first, "name", "")
            if first_name:
                names.append(first_name)
        return names

    def _extract_dead_characters(
        self,
        brief: dict,
        chapters: list[dict],
        chapter_number: int,
        protagonist_names: list[str] | None = None,
    ) -> None:
        """Detect characters that died in previous chapters from actual_summaries.

        Scans actual_summary fields for death keywords and adds entries to
        forbidden_breaks so the Writer knows not to reference them as alive.

        Args:
            brief: Brief dict to update.
            chapters: List of previous chapter dicts.
            chapter_number: Current chapter being generated.
            protagonist_names: List of protagonist names to exclude from detection.
                If None, no protagonist filter is applied (caller should pass).
        """
        if not chapters:
            return

        protagonist_names = protagonist_names or []

        # Death detection patterns (universal — no hardcoded names)
        death_patterns = [
            # X 被处决类 (sentence boundary anchored)
            re.compile(r"(?:^|[，。、])([\u4e00-\u9fa5]{2,4})(?:被)?(?:处决|处死|杀死|斩杀|斩首|击杀|阵亡|毙命|身死|咽气|气绝)"),
            # X 已死亡
            re.compile(r"(?:^|[，。、])([\u4e00-\u9fa5]{2,4})已死亡"),
            # Subject + 处决了/杀了 + Object — captures the victim (second name)
            re.compile(r"(?:[\u4e00-\u9fa5]{2,4})(?:亲手)?(?:杀了|处决了|斩了|斩杀了)([\u4e00-\u9fa5]{2,4})"),
        ]

        # Generic pronouns/common words that are never character names
        _bad_names = {
            "他", "她", "他们", "她们", "那人", "众人", "敌人",
            "大家", "所有", "村民", "矿工", "士兵", "下属", "部下",
            "敌方", "对方", "对手", "无人", "几人", "人员",
            "本章", "事件", "事情", "人马", "众生",
        }
        # Add protagonist names to bad list
        _bad_names.update(protagonist_names)

        # Verb-prefix characters that indicate the capture is a verb phrase, not a name
        _verb_prefix_chars = "且暂而把就让被使因如已未即将刚也都还又再"
        # Filler chars that suggest the capture is a fragment, not a name
        _filler_chars = ("无", "了", "的", "几", "成", "伤", "亡", "死")

        dead_chars: set[str] = set()

        for ch in chapters:
            ch_n = ch.get("chapter_number", 0)
            if ch_n >= chapter_number:
                continue
            summary = ch.get("actual_summary", "")
            if not summary:
                continue
            for pattern in death_patterns:
                for m in pattern.finditer(summary):
                    name = m.group(1).strip()
                    if not name or len(name) < 2:
                        continue
                    if name in _bad_names:
                        continue
                    # Skip if contains any protagonist name as substring
                    if any(p and p in name for p in protagonist_names):
                        continue
                    # Skip if contains filler chars
                    if any(bad in name for bad in _filler_chars):
                        continue
                    # Skip if starts with verb prefix
                    if name[0] in _verb_prefix_chars:
                        continue
                    dead_chars.add(name)

        if dead_chars:
            for name in dead_chars:
                brief["forbidden_breaks"].append(
                    f"{name} 已死亡（前文章节中），不可作为活人出现，只能以'{name}余部'、'{name}残部'、'{name}的旧部'等形式提及"
                )

    def _extract_volume_progress(
        self,
        brief: dict[str, Any],
        chapter_number: int,
        novel_data: dict,
    ) -> None:
        """Extract volume progress from milestone data in novel_data."""
        try:
            from src.novel.services.milestone_tracker import MilestoneTracker

            tracker = MilestoneTracker(novel_data)
            progress = tracker.compute_volume_progress(chapter_number)
            if progress:
                brief["volume_progress"] = progress
        except Exception:
            log.warning("卷进度提取失败", exc_info=True)

    def _extract_active_entities(
        self,
        brief: dict[str, Any],
        chapter_number: int,
    ) -> None:
        """Inject recently-active entities grouped by type.

        Queries entities mentioned in the last 3 chapters from StructuredDB
        and stores them under ``brief["active_entities"]`` keyed by entity type.
        Degrades gracefully when the DB has no entity tables or data.
        """
        if not self.db:
            return

        try:
            entities = self.db.query_entities_by_chapter_range(
                from_chapter=max(1, chapter_number - 3),
                to_chapter=chapter_number - 1,
            )

            if not entities:
                return

            # Group by entity type
            by_type: dict[str, list[str]] = {}
            for ent in entities:
                t = ent.get("entity_type", "other")
                name = ent.get("canonical_name", "")
                if name:
                    by_type.setdefault(t, []).append(name)

            if by_type:
                brief["active_entities"] = by_type
        except Exception:
            log.debug("活跃实体提取失败", exc_info=True)

    def _extract_pending_foreshadowings(
        self,
        brief: dict[str, Any],
        chapter_number: int,
    ) -> None:
        """注入待回收/遗忘伏笔列表 (P1: Foreshadowing Graph)。

        从 knowledge_graph 查询 pending 伏笔，分类为 forgotten 和 normal，
        存入 brief["pending_foreshadowings"] 和 brief["forgotten_foreshadowings"]。
        """
        if self.knowledge_graph is None:
            return

        try:
            pending = self.knowledge_graph.get_pending_foreshadowings(chapter_number)

            forgotten = [f for f in pending if f.get("is_forgotten")]
            normal = [f for f in pending if not f.get("is_forgotten")]

            brief["pending_foreshadowings"] = normal[:5]
            brief["forgotten_foreshadowings"] = forgotten[:3]
        except Exception:
            log.warning("伏笔图谱查询失败", exc_info=True)

    def _extract_recommended_payoffs(
        self,
        brief: dict[str, Any],
        chapter_brief: dict | None,
        chapter_number: int,
    ) -> None:
        """Combine chapter_brief payoffs with approaching-deadline debts."""
        # From chapter_brief
        if chapter_brief and isinstance(chapter_brief, dict):
            payoff = chapter_brief.get("payoff")
            if payoff:
                brief["recommended_payoffs"].append(
                    f"本章任务书推荐兑现: {payoff}"
                )

            foreshadowing_collect = chapter_brief.get("foreshadowing_collect")
            if foreshadowing_collect:
                if isinstance(foreshadowing_collect, list):
                    for item in foreshadowing_collect:
                        brief["recommended_payoffs"].append(
                            f"伏笔收回: {item}"
                        )
                elif isinstance(foreshadowing_collect, str):
                    brief["recommended_payoffs"].append(
                        f"伏笔收回: {foreshadowing_collect}"
                    )

        # From obligation tracker -- debts approaching deadline
        if self.obligation_tracker is not None:
            try:
                debts = self.obligation_tracker.get_debts_for_chapter(
                    chapter_number
                )
            except Exception:
                debts = []

            for debt in debts:
                urgency = debt.get("urgency_level", "normal")
                if urgency in ("critical", "high"):
                    desc = debt.get("description", "")
                    source = debt.get("source_chapter", "?")
                    brief["recommended_payoffs"].append(
                        f"推进: {desc} (来自第{source}章, 紧急度: {urgency})"
                    )
