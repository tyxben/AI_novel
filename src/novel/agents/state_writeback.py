"""StateWriteback - Post-write state extraction and persistence

Extracts narrative state changes from a generated chapter and writes them
back to persistent storage.

Handles:
- Character changes: injuries, power-ups, relationship shifts, new abilities
- World changes: new locations discovered, factions introduced, rules revealed
- Foreshadowing: marks planted/collected foreshadowing
- Arc progress: updates story arc completion rates
- Outline sync: updates the current chapter's outline with actual content summary
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import uuid4

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]

from src.novel.agents.state import Decision, NovelState

log = logging.getLogger("novel")


# ---------------------------------------------------------------------------
# Helper: decision factory
# ---------------------------------------------------------------------------


def _make_decision(
    step: str,
    decision: str,
    reason: str,
    data: dict[str, Any] | None = None,
) -> Decision:
    """Create a StateWriteback decision record."""
    return Decision(
        agent="StateWriteback",
        step=step,
        decision=decision,
        reason=reason,
        data=data,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


# ---------------------------------------------------------------------------
# Rule-based keyword tables (shared with _extract_character_snapshot)
# ---------------------------------------------------------------------------

_LOCATION_KW = (
    "客栈", "酒楼", "山洞", "广场", "大殿", "密室", "街道", "城门",
    "书房", "卧室", "花园", "市集", "学院", "宫殿", "战场", "森林",
    "河边", "山顶", "谷底", "码头", "府邸", "府中", "院中", "门口",
    "城中", "城外", "山下", "洞中", "阵前", "殿中", "房间", "帐篷",
    "城池", "村庄", "小巷", "客房", "厅堂", "密道", "湖边", "崖边",
    "断崖", "洞穴", "废墟",
)

_INJURY_KW = (
    "重伤", "轻伤", "受伤", "吐血", "昏迷", "中毒", "虚弱",
    "伤势", "断臂", "失血", "濒死", "瘫倒",
)

_HEALTHY_KW = ("痊愈", "恢复", "无恙", "康复", "好转")

_ABILITY_KW = (
    "领悟", "学会", "掌握", "习得", "觉醒", "练成", "突破",
    "获得", "融合", "炼成", "悟出", "参悟",
)

_POWER_KW = (
    "突破", "晋级", "进阶", "升级", "觉醒", "领悟", "化神",
    "筑基", "金丹", "元婴", "渡劫", "飞升", "凝气", "结丹",
)

_RELATIONSHIP_KW = {
    "结盟": ("结盟", "联手", "合作", "结为", "盟友"),
    "敌对": ("反目", "敌对", "仇敌", "翻脸", "决裂"),
    "初识": ("初识", "初次见面", "相遇", "认识", "邂逅"),
    "师徒": ("拜师", "收徒", "师父", "师傅"),
    "友好": ("救命之恩", "信任", "感激", "相助", "好感"),
}

_EMOTION_KW = {
    "愤怒": ("怒", "暴怒", "愤怒", "恼怒", "大怒"),
    "悲伤": ("悲", "痛哭", "泪", "哀", "悲伤", "悲痛", "哭泣"),
    "恐惧": ("恐惧", "害怕", "惊恐", "颤抖", "胆寒"),
    "喜悦": ("喜", "笑", "高兴", "欣慰", "开心", "大喜"),
    "焦虑": ("焦虑", "不安", "忧虑", "担忧", "焦急"),
    "坚定": ("坚定", "决心", "下定决心", "毅然", "义无反顾"),
    "震惊": ("震惊", "惊讶", "愕然", "大惊", "骇然"),
    "平静": ("平静", "淡然", "冷静", "从容"),
}

_WORLD_LOCATION_PATTERNS = (
    r"(?:来到|抵达|进入|踏入|走进|到达|发现)(?:了)?(.{2,10})",
)

_WORLD_FACTION_KW = (
    "门派", "宗门", "帮派", "势力", "组织", "家族", "王朝",
    "军队", "商会", "教派", "联盟", "暗部",
)

_FORESHADOWING_PLANT_KW = (
    "暗示", "隐约", "似乎", "不为人知", "秘密", "留下",
    "悄悄", "谜团", "伏笔", "征兆", "预兆", "隐藏",
)

_FORESHADOWING_COLLECT_KW = (
    "原来", "终于", "真相", "揭开", "谜底", "恍然大悟",
    "这才明白", "难怪", "怪不得", "果然", "印证",
)


# ---------------------------------------------------------------------------
# LLM extraction prompt
# ---------------------------------------------------------------------------

_EXTRACTION_SYSTEM_PROMPT = """\
你是小说叙事状态分析师。从章节文本中提取以下变化：

1. 角色变化：受伤/恢复、获得新能力、关系变化（敌→友、陌生→认识等）、情绪转变、位置移动
2. 世界观变化：新地点、新势力、新规则、新物品
3. 伏笔：本章埋下的新伏笔、本章回收的旧伏笔
4. 弧线推进：哪条故事线有进展、推进了多少（0.0~1.0之间的增量）
5. 章节摘要：一句话概括本章核心事件

只提取明确发生的变化，不要推测。输出严格 JSON 格式如下（示例字段值仅供格式参考）：
{
    "character_updates": [
        {"name": "角色名", "changes": {"health": "状态变化", "new_ability": "新能力", "relationship": {"另一角色": "关系变化"}, "location": "新位置", "emotion": "情绪状态"}}
    ],
    "world_updates": [
        {"type": "new_location", "name": "新地点名称", "description": "地点描述"}
    ],
    "foreshadowing_planted": [
        {"description": "本章新埋的伏笔描述", "chapter": %d}
    ],
    "foreshadowing_collected": [
        {"description": "本章回收的旧伏笔描述", "original_chapter": 2}
    ],
    "arc_updates": [
        {"arc_name": "故事弧线名称", "progress_delta": 0.15, "phase_note": "阶段进展说明"}
    ],
    "outline_summary": "本章核心事件的一句话概括"
}

如果某类变化没有发生，对应字段输出空数组 [] 或空字符串。"""


# ---------------------------------------------------------------------------
# StateWriteback class
# ---------------------------------------------------------------------------


class StateWriteback:
    """Extracts narrative state changes from a generated chapter and
    writes them back to persistent storage.

    Handles:
    - Character changes: injuries, power-ups, relationship shifts, new abilities
    - World changes: new locations discovered, factions introduced, rules revealed
    - Foreshadowing: marks planted/collected foreshadowing
    - Arc progress: updates story arc completion rates
    - Outline sync: updates the current chapter's outline with actual content summary
    """

    def __init__(self, llm_client: Any | None = None):
        self.llm = llm_client

    # ------------------------------------------------------------------
    # Public API: extract
    # ------------------------------------------------------------------

    def extract_changes(
        self,
        chapter_text: str,
        chapter_number: int,
        characters: list[dict] | None = None,
        world_setting: dict | None = None,
        chapter_brief: dict | None = None,
    ) -> dict:
        """Extract all narrative state changes from the chapter text.

        Uses LLM extraction when available, otherwise falls back to
        rule-based keyword matching.

        Returns:
            Dict with keys: character_updates, world_updates,
            foreshadowing_planted, foreshadowing_collected,
            arc_updates, outline_summary
        """
        if not chapter_text:
            return _empty_changes()

        if self.llm is not None:
            try:
                return self._extract_via_llm(
                    chapter_text, chapter_number, characters, world_setting, chapter_brief
                )
            except Exception as exc:
                log.warning("LLM extraction failed, falling back to rule-based: %s", exc)

        return self._extract_rule_based(
            chapter_text, chapter_number, characters, world_setting
        )

    # ------------------------------------------------------------------
    # Public API: write back
    # ------------------------------------------------------------------

    def write_back(
        self,
        changes: dict,
        chapter_number: int,
        state: dict,
        memory: Any | None = None,
        obligation_tracker: Any | None = None,
    ) -> dict:
        """Write extracted changes back to persistent storage.

        Updates:
        - state["characters"]: merge character_updates into character profiles
        - state["world_setting"]: merge world_updates
        - memory.structured_db: character states, facts
        - obligation_tracker: mark fulfilled debts based on foreshadowing_collected
        - state["outline"]: update current chapter's summary

        Returns a summary dict of what was updated.
        """
        summary: dict[str, Any] = {
            "characters_updated": 0,
            "world_updates_applied": 0,
            "foreshadowing_planted": 0,
            "foreshadowing_collected": 0,
            "debts_fulfilled": 0,
            "outline_updated": False,
        }

        # --- 1. Character updates ---
        summary["characters_updated"] = self._merge_character_updates(
            changes.get("character_updates", []),
            state,
            memory,
            chapter_number,
        )

        # --- 2. World setting updates ---
        summary["world_updates_applied"] = self._merge_world_updates(
            changes.get("world_updates", []),
            state,
            memory,
            chapter_number,
        )

        # --- 3. Foreshadowing planted → record as facts ---
        planted = changes.get("foreshadowing_planted", [])
        summary["foreshadowing_planted"] = self._record_foreshadowing_planted(
            planted, memory, chapter_number
        )

        # --- 4. Foreshadowing collected → mark debts fulfilled ---
        collected = changes.get("foreshadowing_collected", [])
        summary["foreshadowing_collected"] = len(collected)
        summary["debts_fulfilled"] = self._mark_collected_debts(
            collected, obligation_tracker, chapter_number
        )

        # --- 5. Outline summary update ---
        outline_summary = changes.get("outline_summary", "")
        if outline_summary:
            summary["outline_updated"] = self._update_outline_summary(
                state, chapter_number, outline_summary
            )

        return summary

    # ------------------------------------------------------------------
    # LLM extraction
    # ------------------------------------------------------------------

    def _extract_via_llm(
        self,
        chapter_text: str,
        chapter_number: int,
        characters: list[dict] | None,
        world_setting: dict | None,
        chapter_brief: dict | None,
    ) -> dict:
        """Use a single LLM call to extract all changes."""
        from src.novel.utils import extract_json_from_llm

        char_names = []
        if characters:
            for c in characters:
                name = c.get("name", "") if isinstance(c, dict) else getattr(c, "name", "")
                if name:
                    char_names.append(name)

        user_parts = [f"## 第{chapter_number}章正文\n{chapter_text}"]
        if char_names:
            user_parts.append(f"\n## 已知角色\n{', '.join(char_names)}")
        if chapter_brief:
            user_parts.append(f"\n## 章节任务书摘要\n{chapter_brief}")

        system_prompt = _EXTRACTION_SYSTEM_PROMPT % chapter_number

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n".join(user_parts)},
        ]

        response = self.llm.chat(messages, temperature=0.3, json_mode=True, max_tokens=2048)
        result = extract_json_from_llm(response.content)

        # Normalize and validate the result
        return _normalize_changes(result, chapter_number)

    # ------------------------------------------------------------------
    # Rule-based extraction
    # ------------------------------------------------------------------

    def _extract_rule_based(
        self,
        chapter_text: str,
        chapter_number: int,
        characters: list[dict] | None,
        world_setting: dict | None,
    ) -> dict:
        """Rule-based extraction using keyword matching."""
        changes = _empty_changes()

        sentences = re.split(r"[。！？\n]", chapter_text)
        sentences = [s.strip() for s in sentences if s.strip()]

        # --- Character changes ---
        char_names = []
        if characters:
            for c in characters:
                name = c.get("name", "") if isinstance(c, dict) else getattr(c, "name", "")
                if name:
                    char_names.append(name)

        for name in char_names:
            char_change = self._extract_char_changes_rule(name, sentences)
            if char_change:
                changes["character_updates"].append({
                    "name": name,
                    "changes": char_change,
                })

        # --- World updates ---
        changes["world_updates"] = self._extract_world_updates_rule(sentences)

        # --- Foreshadowing ---
        changes["foreshadowing_planted"] = self._extract_foreshadowing_planted_rule(
            sentences, chapter_number
        )
        changes["foreshadowing_collected"] = self._extract_foreshadowing_collected_rule(
            sentences
        )

        # --- Outline summary (first + last sentence heuristic) ---
        if sentences:
            first = sentences[0][:50] if sentences else ""
            last = sentences[-1][:50] if len(sentences) > 1 else ""
            changes["outline_summary"] = f"{first}...{last}" if last else first

        return changes

    def _extract_char_changes_rule(
        self, char_name: str, sentences: list[str]
    ) -> dict[str, Any]:
        """Extract changes for a single character using keyword matching."""
        relevant = [s for s in reversed(sentences) if char_name in s]
        if not relevant:
            return {}

        changes: dict[str, Any] = {}

        for sent in relevant:
            # Health
            if "health" not in changes:
                for kw in _INJURY_KW:
                    if kw in sent:
                        changes["health"] = kw
                        break
                if "health" not in changes:
                    for kw in _HEALTHY_KW:
                        if kw in sent:
                            changes["health"] = kw
                            break

            # New abilities
            if "new_ability" not in changes:
                for kw in _ABILITY_KW:
                    if kw in sent:
                        # Try to extract ability name from context
                        m = re.search(rf"{kw}(?:了)?(.{{2,8}})", sent)
                        if m:
                            changes["new_ability"] = m.group(1).strip("，。、！？ ")
                        else:
                            changes["new_ability"] = kw
                        break

            # Power level
            if "power_level" not in changes:
                for kw in _POWER_KW:
                    if kw in sent:
                        changes["power_level"] = kw
                        break

            # Location
            if "location" not in changes:
                for kw in _LOCATION_KW:
                    if kw in sent:
                        changes["location"] = kw
                        break

            # Emotion
            if "emotion" not in changes:
                for emotion, keywords in _EMOTION_KW.items():
                    if any(kw in sent for kw in keywords):
                        changes["emotion"] = emotion
                        break

            # Relationship (check all other known characters)
            if "relationship" not in changes:
                for rel_type, keywords in _RELATIONSHIP_KW.items():
                    if any(kw in sent for kw in keywords):
                        changes["relationship"] = rel_type
                        break

            # Early exit only when ALL detector fields are filled
            # (health, new_ability, power_level, location, emotion, relationship)
            if len(changes) >= 6:
                break

        return changes

    def _extract_world_updates_rule(self, sentences: list[str]) -> list[dict]:
        """Extract world updates from sentences."""
        updates: list[dict] = []
        seen_locations: set[str] = set()

        for sent in sentences:
            # New locations discovered
            for pattern in _WORLD_LOCATION_PATTERNS:
                for m in re.finditer(pattern, sent):
                    loc_name = m.group(1).strip("，。、！？ ")
                    if loc_name and loc_name not in seen_locations and len(loc_name) >= 2:
                        seen_locations.add(loc_name)
                        updates.append({
                            "type": "new_location",
                            "name": loc_name,
                            "description": sent[:60],
                        })

            # New factions/organizations mentioned
            for kw in _WORLD_FACTION_KW:
                if kw in sent:
                    # Try to extract the faction name
                    m = re.search(rf"(.{{2,6}}){kw}", sent)
                    if m:
                        faction_name = m.group(1).strip("，。、！？的了 ") + kw
                        if len(faction_name) >= 3:
                            updates.append({
                                "type": "new_faction",
                                "name": faction_name,
                                "description": sent[:60],
                            })
                    break  # Only one faction per sentence

        # Deduplicate: keep unique by name
        seen: set[str] = set()
        deduped: list[dict] = []
        for u in updates:
            if u["name"] not in seen:
                seen.add(u["name"])
                deduped.append(u)
        return deduped[:5]  # Cap at 5 updates per chapter

    def _extract_foreshadowing_planted_rule(
        self, sentences: list[str], chapter_number: int
    ) -> list[dict]:
        """Detect potential foreshadowing planted in the chapter."""
        planted: list[dict] = []
        for sent in sentences:
            score = sum(1 for kw in _FORESHADOWING_PLANT_KW if kw in sent)
            if score >= 2:  # Need at least 2 indicators
                planted.append({
                    "description": sent[:80],
                    "chapter": chapter_number,
                })
        return planted[:3]  # Cap at 3

    def _extract_foreshadowing_collected_rule(
        self, sentences: list[str]
    ) -> list[dict]:
        """Detect potential foreshadowing collected (paid off) in the chapter."""
        collected: list[dict] = []
        for sent in sentences:
            score = sum(1 for kw in _FORESHADOWING_COLLECT_KW if kw in sent)
            if score >= 2:  # Need at least 2 indicators
                # Try to extract original chapter reference
                original_chapter = None
                m = re.search(r"第(\d+)章", sent)
                if m:
                    original_chapter = int(m.group(1))
                collected.append({
                    "description": sent[:80],
                    "original_chapter": original_chapter,
                })
        return collected[:3]  # Cap at 3

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _merge_character_updates(
        self,
        updates: list[dict],
        state: dict,
        memory: Any | None,
        chapter_number: int,
    ) -> int:
        """Merge character updates into state and memory. Returns count."""
        if not updates:
            return 0

        characters = state.get("characters") or []
        count = 0

        for update in updates:
            name = update.get("name", "")
            if not name:
                continue

            char_changes = update.get("changes", {})
            if not char_changes:
                continue

            # Find matching character in state
            for char in characters:
                char_name = char.get("name", "") if isinstance(char, dict) else getattr(char, "name", "")
                if char_name != name:
                    continue

                if not isinstance(char, dict):
                    # Can't modify non-dict characters
                    continue

                # Merge changes into the character dict (ADD/UPDATE only, never remove)
                if char_changes.get("health"):
                    char.setdefault("status", {})
                    if isinstance(char.get("status"), dict):
                        char["status"]["health"] = char_changes["health"]

                if char_changes.get("new_ability"):
                    abilities = char.get("abilities", [])
                    if isinstance(abilities, list):
                        new_ab = char_changes["new_ability"]
                        if new_ab not in abilities:
                            abilities.append(new_ab)
                            char["abilities"] = abilities

                if char_changes.get("power_level"):
                    char.setdefault("status", {})
                    if isinstance(char.get("status"), dict):
                        char["status"]["power_level"] = char_changes["power_level"]

                if char_changes.get("location"):
                    char.setdefault("status", {})
                    if isinstance(char.get("status"), dict):
                        char["status"]["location"] = char_changes["location"]

                if char_changes.get("emotion"):
                    char.setdefault("status", {})
                    if isinstance(char.get("status"), dict):
                        char["status"]["emotional_state"] = char_changes["emotion"]

                if char_changes.get("relationship"):
                    relationships = char.get("relationships", {})
                    if isinstance(relationships, dict):
                        rel_data = char_changes["relationship"]
                        if isinstance(rel_data, dict):
                            relationships.update(rel_data)
                        # else: relationship is a string type, we store it as a note
                        char["relationships"] = relationships

                count += 1

                # Persist to structured DB if available
                if memory and hasattr(memory, "structured_db") and memory.structured_db:
                    try:
                        char_id = char.get("character_id", char_name)
                        memory.structured_db.insert_character_state(
                            character_id=char_id,
                            chapter=chapter_number,
                            location=char_changes.get("location", ""),
                            health=char_changes.get("health", ""),
                            emotional_state=char_changes.get("emotion", ""),
                            power_level=char_changes.get("power_level", ""),
                        )
                    except Exception as exc:
                        log.debug("Failed to persist character state to DB: %s", exc)

                break  # Found the matching character

        return count

    def _merge_world_updates(
        self,
        updates: list[dict],
        state: dict,
        memory: Any | None,
        chapter_number: int,
    ) -> int:
        """Merge world updates into state. Returns count."""
        if not updates:
            return 0

        world_setting = state.get("world_setting")
        if world_setting is None:
            world_setting = {}
            state["world_setting"] = world_setting

        if not isinstance(world_setting, dict):
            return 0

        count = 0

        for update in updates:
            update_type = update.get("type", "")
            name = update.get("name", "")
            description = update.get("description", "")

            if not name:
                continue

            if update_type == "new_location":
                locations = world_setting.setdefault("discovered_locations", [])
                if isinstance(locations, list):
                    # Avoid duplicates
                    existing_names = {
                        loc.get("name", "") if isinstance(loc, dict) else str(loc)
                        for loc in locations
                    }
                    if name not in existing_names:
                        locations.append({
                            "name": name,
                            "description": description,
                            "discovered_chapter": chapter_number,
                        })
                        count += 1

            elif update_type == "new_faction":
                factions = world_setting.setdefault("discovered_factions", [])
                if isinstance(factions, list):
                    existing_names = {
                        f.get("name", "") if isinstance(f, dict) else str(f)
                        for f in factions
                    }
                    if name not in existing_names:
                        factions.append({
                            "name": name,
                            "description": description,
                            "discovered_chapter": chapter_number,
                        })
                        count += 1

            else:
                # Generic update
                extras = world_setting.setdefault("extras", [])
                if isinstance(extras, list):
                    extras.append({
                        "type": update_type,
                        "name": name,
                        "description": description,
                        "chapter": chapter_number,
                    })
                    count += 1

            # Persist to memory as fact
            if memory and hasattr(memory, "structured_db") and memory.structured_db:
                try:
                    from src.novel.models.memory import Fact

                    fact_type = "location" if update_type == "new_location" else "event"
                    fact = Fact(
                        chapter=chapter_number,
                        type=fact_type,
                        content=f"{name}: {description}",
                        storage_layer="structured",
                    )
                    memory.structured_db.insert_fact(fact)
                except Exception as exc:
                    log.debug("Failed to persist world update as fact: %s", exc)

        return count

    def _record_foreshadowing_planted(
        self,
        planted: list[dict],
        memory: Any | None,
        chapter_number: int,
    ) -> int:
        """Record planted foreshadowing as facts in memory."""
        if not planted:
            return 0

        count = 0
        for item in planted:
            desc = item.get("description", "")
            if not desc:
                continue

            if memory and hasattr(memory, "structured_db") and memory.structured_db:
                try:
                    from src.novel.models.memory import Fact

                    fact = Fact(
                        chapter=chapter_number,
                        type="event",
                        content=f"[伏笔] {desc}",
                        storage_layer="structured",
                    )
                    memory.structured_db.insert_fact(fact)
                except Exception as exc:
                    log.debug("Failed to record foreshadowing fact: %s", exc)

            count += 1

        return count

    def _mark_collected_debts(
        self,
        collected: list[dict],
        obligation_tracker: Any | None,
        chapter_number: int,
    ) -> int:
        """Try to match collected foreshadowing with existing debts."""
        if not collected or not obligation_tracker:
            return 0

        fulfilled_count = 0
        try:
            debts = obligation_tracker.get_debts_for_chapter(chapter_number + 1)
        except Exception:
            return 0

        for item in collected:
            desc = item.get("description", "")
            original_ch = item.get("original_chapter")
            if not desc:
                continue

            for debt in debts:
                if _is_matching_debt(debt, desc, original_ch):
                    try:
                        obligation_tracker.mark_debt_fulfilled(
                            debt["debt_id"],
                            chapter_number,
                            note=f"Foreshadowing collected: {desc[:50]}",
                        )
                        fulfilled_count += 1
                    except Exception as exc:
                        log.debug("Failed to mark debt fulfilled: %s", exc)
                    break  # One collected item matches one debt

        return fulfilled_count

    @staticmethod
    def _update_outline_summary(
        state: dict, chapter_number: int, summary: str
    ) -> bool:
        """Update the outline entry for the given chapter with actual summary."""
        outline = state.get("outline")
        if not outline or not isinstance(outline, dict):
            return False

        chapters = outline.get("chapters", [])
        for ch in chapters:
            if ch.get("chapter_number") == chapter_number:
                ch["chapter_summary"] = summary
                return True

        return False


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _empty_changes() -> dict:
    """Return an empty changes dict."""
    return {
        "character_updates": [],
        "world_updates": [],
        "foreshadowing_planted": [],
        "foreshadowing_collected": [],
        "arc_updates": [],
        "outline_summary": "",
    }


def _normalize_changes(raw: dict, chapter_number: int) -> dict:
    """Normalize LLM output into expected format."""
    result = _empty_changes()

    if not isinstance(raw, dict):
        return result

    # character_updates
    cu = raw.get("character_updates", [])
    if isinstance(cu, list):
        for item in cu:
            if isinstance(item, dict) and item.get("name"):
                result["character_updates"].append(item)

    # world_updates
    wu = raw.get("world_updates", [])
    if isinstance(wu, list):
        for item in wu:
            if isinstance(item, dict) and item.get("name"):
                result["world_updates"].append(item)

    # foreshadowing_planted
    fp = raw.get("foreshadowing_planted", [])
    if isinstance(fp, list):
        for item in fp:
            if isinstance(item, dict) and item.get("description"):
                item.setdefault("chapter", chapter_number)
                result["foreshadowing_planted"].append(item)

    # foreshadowing_collected
    fc = raw.get("foreshadowing_collected", [])
    if isinstance(fc, list):
        for item in fc:
            if isinstance(item, dict) and item.get("description"):
                result["foreshadowing_collected"].append(item)

    # arc_updates
    au = raw.get("arc_updates", [])
    if isinstance(au, list):
        for item in au:
            if isinstance(item, dict) and item.get("arc_name"):
                result["arc_updates"].append(item)

    # outline_summary
    os_val = raw.get("outline_summary", "")
    if isinstance(os_val, str):
        result["outline_summary"] = os_val

    return result


def _is_matching_debt(
    debt: dict, collected_desc: str, original_chapter: int | None
) -> bool:
    """Heuristic: check if a collected foreshadowing matches a pending debt.

    Matching strategy:
    1. If original_chapter is provided, check source_chapter match
    2. Check keyword overlap between debt description and collected description
    """
    # If we know the original chapter, it must match the debt source
    if original_chapter is not None:
        if debt.get("source_chapter") != original_chapter:
            return False

    # Keyword overlap heuristic
    debt_desc = debt.get("description", "")
    if not debt_desc or not collected_desc:
        return False

    # Simple overlap: count shared 2-char substrings
    debt_chars = {debt_desc[i:i + 2] for i in range(len(debt_desc) - 1)}
    collected_chars = {collected_desc[i:i + 2] for i in range(len(collected_desc) - 1)}

    if not debt_chars or not collected_chars:
        return False

    overlap = len(debt_chars & collected_chars)
    overlap_ratio = overlap / min(len(debt_chars), len(collected_chars))

    return overlap_ratio >= 0.3


def _extract_and_record_debts(
    debt_extractor: Any,
    obligation_tracker: Any,
    chapter_text: str,
    chapter_number: int,
) -> int:
    """Extract narrative debts from the chapter and register them.

    Bridges ``DebtExtractor`` (post-write extraction) into
    ``ObligationTracker`` so the ledger stops running empty.

    Idempotent: a debt whose description duplicates an existing debt from
    the same source chapter (rewrite/resume of the same chapter) is
    skipped.  Debts within the same batch are deduplicated as well.

    Returns:
        Number of debts newly registered.
    """
    from src.novel.services.debt_extractor import DebtExtractor

    result = debt_extractor.extract_from_chapter(
        chapter_text=chapter_text,
        chapter_number=chapter_number,
    )
    debts = result.get("debts", []) if isinstance(result, dict) else []
    if not debts:
        return 0

    try:
        existing = obligation_tracker.get_debts_by_source(chapter_number)
    except Exception:
        existing = []

    added = 0
    for debt in debts:
        desc = debt.get("description", "")
        if not desc:
            continue
        if any(
            old.get("description") == desc
            or DebtExtractor._is_similar(debt, old)
            for old in existing
        ):
            continue
        obligation_tracker.add_debt(
            debt_id=debt.get("debt_id") or f"debt_{chapter_number}_{len(existing)}_{uuid4().hex[:6]}",
            source_chapter=chapter_number,
            debt_type=debt.get("type", "pay_within_3"),
            description=desc,
            target_chapter=debt.get("target_chapter"),
            urgency_level=debt.get("urgency_level", "normal"),
            character_pending=debt.get("character_pending_actions"),
            emotional_debt=debt.get("emotional_debt"),
        )
        existing.append(debt)
        added += 1

    if added:
        log.info("第%d章提取登记 %d 条叙事债务", chapter_number, added)
    return added


_DEAD_STATUS_KEYWORDS: tuple[str, ...] = (
    "死亡", "已故", "身亡", "阵亡", "殒命", "丧命", "dead", "deceased",
)
_CHARACTER_STATUS_ENUM: frozenset[str] = frozenset({
    "active", "retired", "deceased", "absent",
})


def _is_character_marked_dead(char: Any) -> bool:
    """检查角色档案中是否已标记为死亡（兼容 dict 与 Pydantic 模型对象）。"""
    if isinstance(char, dict):
        if char.get("is_dead") is True or char.get("alive") is False:
            return True
        status = char.get("status")
    else:
        if getattr(char, "is_dead", None) is True or getattr(char, "alive", None) is False:
            return True
        status = getattr(char, "status", None)

    if isinstance(status, dict):
        if status.get("is_dead") is True or status.get("alive") is False:
            return True
        health_text = str(status.get("health") or "")
        if any(k in health_text.lower() for k in _DEAD_STATUS_KEYWORDS):
            return True
    elif isinstance(status, str):
        if any(k in status.lower() for k in _DEAD_STATUS_KEYWORDS):
            return True
    return False


def _mark_character_dead(
    char: Any,
    chapter_number: int,
    prob_dead: float,
    location: str | None = None,
) -> tuple[Any, bool]:
    """在不破坏 CharacterProfile.status 枚举与原快照的前提下标记角色死亡。

    返回 ``(updated_char, modified)``。
    """
    death_note = f"第{chapter_number}章 d1-2B 核验死亡(P={prob_dead:.2f})"

    if isinstance(char, dict):
        updated = dict(char)
        status = updated.get("status")
        if isinstance(status, dict):
            status_dict = dict(status)
            status_dict["is_dead"] = True
            status_dict["health"] = f"已死亡（第{chapter_number}章，d1-2B核验 P={prob_dead:.2f}）"
            status_dict["death_chapter"] = chapter_number
            if location and not status_dict.get("location"):
                status_dict["location"] = location
            updated["status"] = status_dict
            return updated, True

        if status is None or (isinstance(status, str) and status.strip().lower() in _CHARACTER_STATUS_ENUM):
            updated["status"] = "deceased"
            updated["death_chapter"] = chapter_number
            updated["death_note"] = death_note
            return updated, True

        if isinstance(status, str):
            updated["status"] = "deceased"
            updated["death_chapter"] = chapter_number
            updated["death_note"] = death_note
            return updated, True

        updated["is_dead"] = True
        updated["death_chapter"] = chapter_number
        updated["death_note"] = death_note
        return updated, True

    # 支持带 status 属性的 Pydantic 模型或普通对象
    if hasattr(char, "status"):
        cur_status = getattr(char, "status", None)
        if isinstance(cur_status, dict):
            new_status = dict(cur_status)
            new_status["is_dead"] = True
            new_status["health"] = f"已死亡（第{chapter_number}章，d1-2B核验 P={prob_dead:.2f}）"
            new_status["death_chapter"] = chapter_number
            if location and not new_status.get("location"):
                new_status["location"] = location
            if hasattr(char, "model_copy"):
                try:
                    return char.model_copy(update={"status": new_status}), True
                except Exception:
                    pass
            try:
                setattr(char, "status", new_status)
                return char, True
            except Exception:
                return char, False

        if hasattr(char, "model_copy"):
            try:
                return char.model_copy(update={"status": "deceased"}), True
            except Exception:
                pass
        try:
            setattr(char, "status", "deceased")
            return char, True
        except Exception:
            return char, False

    return char, False


def _extract_character_evidence(chapter_text: str, char_name: str, max_chars: int = 550) -> str:
    """截取角色在本章出场的证据片段。"""
    try:
        from src.novel.services.decision_gate import extract_evidence_snippet

        snippet = extract_evidence_snippet(
            chapter_text,
            char_name,
            top_k=3,
            max_chars=max_chars,
        )
        if snippet and char_name in snippet:
            return snippet
    except Exception:
        pass

    paras = [p.strip() for p in re.split(r"\n+", chapter_text or "") if p.strip()]
    matched = [p for p in paras if char_name in p]
    if matched:
        return "\n".join(matched[:3])[:max_chars]
    return (chapter_text or "")[:max_chars]


def _cross_check_characters_with_decision_gate(
    decision_gate: Any,
    chapter_text: str,
    characters: list[Any],
    current_chapter: int,
    *,
    max_characters: int = 3,
    dead_prob_threshold: float = 0.75,
) -> tuple[list[dict[str, Any]], list[Decision], list[Any]]:
    """使用 System One (d1-2B) 对本章主要出场角色做客观状态交叉核验。

    返回 ``(checks, decisions, updated_characters)``；修改前先拷贝列表与角色 dict，
    避免原地污染 LangGraph 状态快照。
    """
    if (
        decision_gate is None
        or not hasattr(decision_gate, "inspect_character_state")
        or not chapter_text
        or not characters
    ):
        return [], [], list(characters) if characters else []

    updated_characters: list[Any] = list(characters)

    # 确定主角名，供立场判定作参照
    protagonist_name = "主角"
    for c in updated_characters:
        cname = c.get("name", "") if isinstance(c, dict) else getattr(c, "name", "")
        crole = c.get("role", "") if isinstance(c, dict) else getattr(c, "role", "")
        if cname and any(k in str(crole).lower() for k in ("主角", "protagonist", "男主", "女主")):
            protagonist_name = str(cname)
            break
    else:
        first_name = (
            updated_characters[0].get("name", "")
            if isinstance(updated_characters[0], dict)
            else getattr(updated_characters[0], "name", "")
        )
        if first_name:
            protagonist_name = str(first_name)

    # 按正文出现次数排序，最多核验前 max_characters 名出场角色
    appearances: list[tuple[int, int, str, int]] = []
    seen_names: set[str] = set()
    for idx, char in enumerate(updated_characters):
        name = str(char.get("name", "") if isinstance(char, dict) else getattr(char, "name", "")).strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        count = chapter_text.count(name)
        if count > 0:
            appearances.append((count, -idx, name, idx))

    if not appearances:
        return [], [], updated_characters

    appearances.sort(key=lambda item: (-item[0], -item[1]))
    top_chars = appearances[:max_characters]

    checks: list[dict[str, Any]] = []
    newly_marked_dead: list[str] = []
    reason_parts: list[str] = []

    for mention_count, _neg_idx, name, char_idx in top_chars:
        char = updated_characters[char_idx]
        snippet = _extract_character_evidence(chapter_text, name)
        try:
            st = decision_gate.inspect_character_state(
                snippet,
                name,
                protagonist_name=protagonist_name,
            )
        except Exception as exc:
            log.warning("StateWriteback: decision_gate 核验角色 %s 失败（非阻塞）: %s", name, exc)
            continue

        is_dead = bool(getattr(st, "is_dead", False))
        prob_dead = float(getattr(st, "prob_dead", 0.0))
        stance = str(getattr(st, "stance", "neutral"))
        stance_conf = float(getattr(st, "stance_confidence", 0.0))
        injury_level = int(getattr(st, "injury_level", 0))
        location = getattr(st, "location", None)
        latency_ms = float(getattr(st, "latency_ms", 0.0))

        death_marked = False
        if is_dead and prob_dead >= dead_prob_threshold and not _is_character_marked_dead(char):
            updated_char, modified = _mark_character_dead(
                char, current_chapter, prob_dead, location=location
            )
            if modified:
                updated_characters[char_idx] = updated_char
                newly_marked_dead.append(name)
                death_marked = True
                log.info(
                    "第%d章 System One 检测到角色「%s」死亡（P=%.2f），已同步标记角色状态",
                    current_chapter,
                    name,
                    prob_dead,
                )

        check_entry = (
            st.to_dict()
            if hasattr(st, "to_dict")
            else {
                "character_name": name,
                "is_dead": is_dead,
                "prob_dead": round(prob_dead, 4),
                "stance": stance,
                "stance_confidence": round(stance_conf, 4),
                "injury_level": injury_level,
                "location": location,
                "latency_ms": round(latency_ms, 1),
            }
        )
        check_entry["mentions"] = mention_count
        check_entry["death_marked"] = death_marked
        checks.append(check_entry)

        state_label = f"死亡(P={prob_dead:.2f})" if is_dead else f"存活(P_dead={prob_dead:.2f})"
        reason_parts.append(f"{name}: {state_label}/立场={stance}/伤势={injury_level}")

    if not checks:
        return [], [], updated_characters

    if newly_marked_dead:
        decision_text = f"检测到角色死亡并同步标记状态: {', '.join(newly_marked_dead)}"
    else:
        decision_text = f"完成 {len(checks)} 名主要出场角色客观状态交叉核验"

    decision_rec = _make_decision(
        step="decision_gate_character_state",
        decision=decision_text,
        reason="; ".join(reason_parts),
        data={
            "chapter": current_chapter,
            "checked_count": len(checks),
            "newly_marked_dead": newly_marked_dead,
            "checks": checks,
        },
    )
    return checks, [decision_rec], updated_characters


# ---------------------------------------------------------------------------
# LangGraph node function
# ---------------------------------------------------------------------------


def state_writeback_node(state: NovelState, config: Optional[RunnableConfig] = None) -> dict[str, Any]:
    """LangGraph node: CommitWriteback（仅在定稿后执行，零废稿污染）。

    1. 复用 ChapterRuntime 注入的唯一 ProjectUnitOfWork / NovelMemory（杜绝双实例互踩 graph.json）；
    2. 调用 ChapterCommitExtractor 单次合并提取 handoff / actual_summary / beat_signature /
       ledger_changes / debts_added（把原先 4 次独立后处理 LLM 调用收敛为 1 次）；
    3. 写入 StateWriteback.write_back 与 ObligationTracker，并将 committed_extract 写入 state
       供外层 UoW 原子 commit_chapter 落盘。
    """
    decisions: list[Decision] = []
    errors: list[dict] = []

    chapter_text = state.get("current_chapter_text")
    if not chapter_text:
        return {
            "errors": [{"agent": "StateWriteback", "message": "No chapter text, skipping state writeback"}],
            "completed_nodes": ["state_writeback"],
        }

    runtime = (config or {}).get("configurable", {}).get("runtime") if isinstance(config, dict) else None

    current_chapter = state.get("current_chapter", 1)
    characters = state.get("characters") or []
    world_setting = state.get("world_setting")
    chapter_brief = state.get("current_chapter_brief")
    ch_outline = state.get("current_chapter_outline") or {}
    ch_title = str(ch_outline.get("title") or "") if isinstance(ch_outline, dict) else ""

    obligation_tracker = (
        getattr(runtime, "obligation_tracker", None) if runtime is not None else None
    ) or state.get("obligation_tracker")

    # Get LLM client (优先复用 runtime，走 commit_extraction 快模型路由)
    llm = None
    if runtime is not None and hasattr(runtime, "get_llm"):
        try:
            llm = runtime.get_llm("commit_extraction", state)
        except Exception:
            llm = None
    if llm is None:
        try:
            from src.llm.llm_client import create_llm_client
            from src.novel.llm_utils import get_stage_llm_config

            llm_config = get_stage_llm_config(state, "commit_extraction")
            llm = create_llm_client(llm_config)
        except Exception:
            log.info("LLM not available, StateWriteback will use rule-based extraction")

    writeback = StateWriteback(llm)

    # --- Step 1: 单次合并提取（handoff + summary + beat_signature + ledger_changes + debts） ---
    committed_extract: dict[str, Any] = {}
    try:
        from src.novel.services.chapter_commit_extractor import ChapterCommitExtractor

        extractor = ChapterCommitExtractor(llm)
        committed_extract = extractor.extract(
            chapter_text=chapter_text,
            chapter_number=current_chapter,
            title=ch_title,
            characters=characters,
            chapter_brief=chapter_brief if isinstance(chapter_brief, dict) else None,
        )
        changes = committed_extract.get("ledger_changes") or _empty_changes()
    except Exception as exc:
        log.warning("ChapterCommitExtractor 失败，回退 StateWriteback.extract_changes: %s", exc)
        try:
            changes = writeback.extract_changes(
                chapter_text=chapter_text,
                chapter_number=current_chapter,
                characters=characters,
                world_setting=world_setting,
                chapter_brief=chapter_brief,
            )
        except Exception as exc2:
            log.error("StateWriteback extraction failed: %s", exc2)
            return {
                "errors": [{"agent": "StateWriteback", "message": f"Extraction failed: {exc2}"}],
                "completed_nodes": ["state_writeback"],
            }

    # --- Step 2: 优先复用 UoW 的唯一 NovelMemory（彻底避免双实例覆盖 graph.json） ---
    borrowed_memory = getattr(runtime, "memory", None) if runtime is not None else None
    memory = borrowed_memory
    owns_memory = False
    if memory is None:
        novel_id = state.get("novel_id", "")
        workspace = state.get("workspace", "")
        if novel_id and workspace:
            try:
                from src.novel.storage.novel_memory import NovelMemory

                memory = NovelMemory(novel_id, workspace)
                owns_memory = True
            except Exception:
                log.debug("StateWriteback: NovelMemory not available")

    # --- Step 3: Write back ---
    try:
        summary = writeback.write_back(
            changes=changes,
            chapter_number=current_chapter,
            state=state,
            memory=memory,
            obligation_tracker=obligation_tracker,
        )
    except Exception as exc:
        log.error("StateWriteback persistence failed: %s", exc)
        return {
            "errors": [{"agent": "StateWriteback", "message": f"Writeback failed: {exc}"}],
            "completed_nodes": ["state_writeback"],
            "decisions": [_make_decision(
                step="extract_changes",
                decision="Extraction succeeded but writeback failed",
                reason=str(exc),
                data={"changes_keys": list(changes.keys())},
            )],
        }
    finally:
        # 仅关闭自己临时创建的 memory；UoW 借来的 memory 由 UoW 统一保存和关闭
        if owns_memory and memory:
            try:
                memory.close()
            except Exception:
                pass

    # --- Step 3.5: Narrative debt auto-reconciliation (non-blocking) ---
    if obligation_tracker is not None and chapter_text:
        try:
            from src.novel.services.debt_reconciler import reconcile_chapter_debts

            reconcile_summary_text = str(
                committed_extract.get("actual_summary")
                or changes.get("outline_summary")
                or ""
            )
            reconcile_char_names: set[str] = set()
            for char_obj in characters:
                cname = (
                    char_obj.get("name", "")
                    if isinstance(char_obj, dict)
                    else getattr(char_obj, "name", "")
                )
                cname = str(cname or "").strip()
                if len(cname) >= 2:
                    reconcile_char_names.add(cname)

            reconcile_res = reconcile_chapter_debts(
                obligation_tracker,
                current_chapter,
                chapter_text,
                chapter_summary=reconcile_summary_text,
                decision_gate=None,
                character_names=reconcile_char_names,
                allow_long_tail_heuristic=False,
            )
            reconciled_fulfilled = int(reconcile_res.get("fulfilled", 0))
            if reconciled_fulfilled:
                summary["debts_fulfilled"] = (
                    int(summary.get("debts_fulfilled", 0)) + reconciled_fulfilled
                )
            reconciled_abandoned = int(reconcile_res.get("abandoned", 0))
            if reconciled_abandoned:
                summary["debts_abandoned"] = reconciled_abandoned
        except Exception as exc:
            log.warning("StateWriteback: 叙事债自动核销失败（非阻塞）: %s", exc)

    # --- Step 4: Narrative debt registration（优先消费合并提取结果，必要时补充 DebtExtractor） ---
    debts_added = 0
    if obligation_tracker is not None:
        extracted_debts = committed_extract.get("debts_added") or []
        if extracted_debts:
            try:
                from src.novel.services.debt_extractor import DebtExtractor

                try:
                    existing = obligation_tracker.get_debts_by_source(current_chapter)
                except Exception:
                    existing = []
                for debt in extracted_debts:
                    desc = str(debt.get("description") or "").strip()
                    if not desc:
                        continue
                    if any(
                        old.get("description") == desc or DebtExtractor._is_similar(debt, old)
                        for old in existing
                    ):
                        continue
                    obligation_tracker.add_debt(
                        debt_id=debt.get("debt_id") or f"debt_{current_chapter}_{len(existing)}_{uuid4().hex[:6]}",
                        source_chapter=current_chapter,
                        debt_type=debt.get("type", "pay_within_3"),
                        description=desc,
                        target_chapter=debt.get("target_chapter"),
                        urgency_level=debt.get("urgency_level", "normal"),
                        character_pending=debt.get("character_pending_actions"),
                        emotional_debt=debt.get("emotional_debt"),
                    )
                    existing.append(debt)
                    debts_added += 1
            except Exception as exc:
                log.warning("StateWriteback: 合并提取债务登记失败: %s", exc)
        else:
            debt_extractor = (
                getattr(runtime, "debt_extractor", None) if runtime is not None else None
            ) or state.get("debt_extractor")
            if debt_extractor is not None:
                try:
                    debts_added = _extract_and_record_debts(
                        debt_extractor, obligation_tracker, chapter_text, current_chapter
                    )
                except Exception as exc:
                    log.warning("StateWriteback: 债务提取失败（非阻塞）: %s", exc)
    summary["debts_added"] = debts_added

    # --- Step 5: System One (d1-2B) 角色客观状态交叉核验（最多前 3 名出场角色） ---
    updated_characters = state.get("characters")
    decision_gate = (
        getattr(runtime, "decision_gate", None) if runtime is not None else None
    ) or state.get("decision_gate")
    if decision_gate is not None:
        dg_checks, dg_decisions, checked_characters = _cross_check_characters_with_decision_gate(
            decision_gate=decision_gate,
            chapter_text=chapter_text,
            characters=updated_characters or [],
            current_chapter=current_chapter,
        )
        if updated_characters is not None:
            updated_characters = checked_characters
        if dg_checks:
            summary["decision_gate_character_checks"] = dg_checks
            decisions.extend(dg_decisions)

    decisions.append(
        _make_decision(
            step="state_writeback",
            decision="State writeback complete",
            reason=f"Ch{current_chapter}: "
                   f"{summary.get('characters_updated', 0)} chars, "
                   f"{summary.get('world_updates_applied', 0)} world, "
                   f"{summary.get('foreshadowing_planted', 0)} planted, "
                   f"{summary.get('debts_fulfilled', 0)} debts fulfilled, "
                   f"{summary.get('debts_added', 0)} debts added",
            data=summary,
        )
    )

    # 显式返回被 write_back 更新后的 characters / world_setting / outline，
    # 防止真 LangGraph 下因原地改局部变量（如 world_setting 原为 None 时新建 dict）静默丢失！
    result_updates: dict[str, Any] = {
        "committed_extract": committed_extract,
        "decisions": decisions,
        "errors": errors,
        "completed_nodes": ["state_writeback"],
    }
    if updated_characters is not None:
        result_updates["characters"] = updated_characters
    if state.get("world_setting") is not None:
        result_updates["world_setting"] = state["world_setting"]
    if state.get("outline") is not None:
        result_updates["outline"] = state["outline"]
    return result_updates
