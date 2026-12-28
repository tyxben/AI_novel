"""多角色有声广播剧引擎（支持 d1-2B 原生台词归属/情绪判定 + 离线确定性规则 + FFmpeg 多轨合成）。"""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextvars import ContextVar
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

log = logging.getLogger("tts.audio_drama")

_CURRENT_NOVEL_DIR: ContextVar[Path | None] = ContextVar(
    "audio_drama_current_novel_dir", default=None
)

# ---------------------------------------------------------------------------
# Voice Pool & Emotion Prosody
# ---------------------------------------------------------------------------

NARRATOR_SPEAKER = "旁白"
DEFAULT_NARRATOR_VOICE = "zh-CN-YunxiNeural"

AVAILABLE_ZH_VOICES: list[dict[str, str]] = [
    {
        "id": "zh-CN-YunxiNeural",
        "label": "云希（温和清润男声 · 旁白首选）",
        "gender": "male",
        "style": "narration",
    },
    {
        "id": "zh-CN-YunjianNeural",
        "label": "云健（沉稳阳刚男声 · 主角/武者）",
        "gender": "male",
        "style": "action",
    },
    {
        "id": "zh-CN-YunyangNeural",
        "label": "云扬（端庄醇厚男声 · 长老/权谋）",
        "gender": "male",
        "style": "mature",
    },
    {
        "id": "zh-CN-YunxiaNeural",
        "label": "云夏（清朗少年男声 · 少年/机敏）",
        "gender": "male",
        "style": "youth",
    },
    {
        "id": "zh-CN-XiaoxiaoNeural",
        "label": "晓晓（清甜温婉女声 · 女主首选）",
        "gender": "female",
        "style": "gentle",
    },
    {
        "id": "zh-CN-XiaoyiNeural",
        "label": "晓伊（灵动娇俏女声 · 少女/机灵）",
        "gender": "female",
        "style": "lively",
    },
    {
        "id": "zh-CN-liaoning-XiaobeiNeural",
        "label": "晓北（爽朗东北女声 · 豪爽/反差）",
        "gender": "female",
        "style": "humorous",
    },
    {
        "id": "zh-CN-shaanxi-XiaoniNeural",
        "label": "晓妮（干练关中女声 · 侠女/冷艳）",
        "gender": "female",
        "style": "crisp",
    },
]

_MALE_CHARACTER_VOICES: tuple[str, ...] = (
    "zh-CN-YunjianNeural",
    "zh-CN-YunyangNeural",
    "zh-CN-YunxiaNeural",
    "zh-CN-YunxiNeural",
)

_FEMALE_CHARACTER_VOICES: tuple[str, ...] = (
    "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaoyiNeural",
    "zh-CN-shaanxi-XiaoniNeural",
    "zh-CN-liaoning-XiaobeiNeural",
)

EMOTION_PROSODY: dict[str, dict[str, str]] = {
    "calm": {"rate": "+0%", "pitch": "+0Hz"},
    "angry": {"rate": "+12%", "pitch": "+4Hz"},
    "sarcastic": {"rate": "-4%", "pitch": "+2Hz"},
    "fearful": {"rate": "+8%", "pitch": "+5Hz"},
    "sad": {"rate": "-12%", "pitch": "-4Hz"},
    "excited": {"rate": "+14%", "pitch": "+5Hz"},
}

VALID_EMOTIONS: frozenset[str] = frozenset(EMOTION_PROSODY.keys())

ALLOWED_BGM_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
)
_RATE_RE = re.compile(r"^[+-]\d{1,3}%$")
_PITCH_RE = re.compile(r"^[+-]\d{1,3}Hz$")


def resolve_safe_bgm_path(
    bgm_path: str | None,
    allowed_roots: Sequence[Path],
) -> Path | None:
    """校验 BGM 路径必须位于受控根目录内、扩展名合法且文件存在，防任意文件读取。"""
    if bgm_path is None:
        return None
    raw = str(bgm_path).strip()
    if not raw:
        return None

    resolved_roots: list[Path] = []
    for root in allowed_roots or ():
        try:
            resolved_roots.append(Path(root).expanduser().resolve())
        except Exception:
            continue

    if not resolved_roots:
        raise ValueError("BGM 路径不在受控目录内或文件格式不受支持")

    cand_raw = Path(raw).expanduser()
    candidates: list[Path] = []
    if cand_raw.is_absolute():
        candidates.append(cand_raw)
    else:
        for r in resolved_roots:
            candidates.append(r / cand_raw)
        candidates.append(cand_raw)

    for cand in candidates:
        try:
            resolved = cand.resolve()
        except Exception:
            continue
        in_allowed = any(resolved.is_relative_to(r) for r in resolved_roots)
        if not in_allowed:
            continue
        if resolved.suffix.lower() not in ALLOWED_BGM_EXTENSIONS:
            continue
        if resolved.is_file():
            return resolved

    raise ValueError("BGM 路径不在受控目录内或文件格式不受支持")


def _sanitize_rate(raw_rate: Any, fallback: str) -> str:
    val = str(raw_rate or "").strip()
    return val if _RATE_RE.fullmatch(val) else fallback


def _sanitize_pitch(raw_pitch: Any, fallback: str) -> str:
    val = str(raw_pitch or "").strip()
    return val if _PITCH_RE.fullmatch(val) else fallback

# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


@dataclass
class DramaLine:
    """单条广播剧台词/旁白。"""

    index: int
    kind: Literal["narration", "dialogue"]
    speaker: str
    text: str
    emotion: str = "calm"
    voice: str = DEFAULT_NARRATOR_VOICE
    rate: str = "+0%"
    pitch: str = "+0Hz"
    confidence: float = 1.0
    reference_audio: str | None = None
    reference_audio_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "kind": self.kind,
            "speaker": self.speaker,
            "text": self.text,
            "emotion": self.emotion,
            "voice": self.voice,
            "rate": self.rate,
            "pitch": self.pitch,
            "confidence": round(float(self.confidence), 4),
            "reference_audio": self.reference_audio,
            "reference_audio_text": self.reference_audio_text,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], default_index: int = 0) -> "DramaLine":
        emotion = str(data.get("emotion") or "calm").strip().lower()
        if emotion not in VALID_EMOTIONS:
            emotion = "calm"
        prosody = EMOTION_PROSODY[emotion]
        kind_raw = str(data.get("kind") or "narration").strip().lower()
        kind: Literal["narration", "dialogue"] = (
            "dialogue" if kind_raw == "dialogue" else "narration"
        )
        raw_ref = data.get("reference_audio")
        ref_audio = (
            str(raw_ref).strip() or None
            if raw_ref is not None
            else None
        )
        return cls(
            index=int(data.get("index", default_index)),
            kind=kind,
            speaker=str(data.get("speaker") or NARRATOR_SPEAKER),
            text=str(data.get("text") or "").strip(),
            emotion=emotion,
            voice=str(data.get("voice") or DEFAULT_NARRATOR_VOICE),
            rate=_sanitize_rate(data.get("rate"), prosody["rate"]),
            pitch=_sanitize_pitch(data.get("pitch"), prosody["pitch"]),
            confidence=float(data.get("confidence", 1.0)),
            reference_audio=ref_audio,
            reference_audio_text=str(data.get("reference_audio_text") or ""),
        )


@dataclass
class VoiceCastEntry:
    """角色配音映射条目。"""

    character: str
    gender: str
    voice: str
    role_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "character": self.character,
            "gender": self.gender,
            "voice": self.voice,
            "role_hint": self.role_hint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VoiceCastEntry":
        return cls(
            character=str(data.get("character") or NARRATOR_SPEAKER),
            gender=str(data.get("gender") or "unknown"),
            voice=str(data.get("voice") or DEFAULT_NARRATOR_VOICE),
            role_hint=str(data.get("role_hint") or ""),
        )


@dataclass
class AudioDramaScript:
    """单章多角色广播剧完整台本。"""

    novel_id: str
    chapter_number: int
    title: str
    cast: list[VoiceCastEntry] = field(default_factory=list)
    lines: list[DramaLine] = field(default_factory=list)
    used_decision_gate: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "novel_id": self.novel_id,
            "chapter_number": self.chapter_number,
            "title": self.title,
            "cast": [c.to_dict() for c in self.cast],
            "lines": [line.to_dict() for line in self.lines],
            "used_decision_gate": self.used_decision_gate,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AudioDramaScript":
        cast = [
            VoiceCastEntry.from_dict(c)
            for c in (data.get("cast") or [])
            if isinstance(c, dict)
        ]
        lines = [
            DramaLine.from_dict(item, default_index=i)
            for i, item in enumerate(data.get("lines") or [])
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        return cls(
            novel_id=str(data.get("novel_id") or ""),
            chapter_number=int(data.get("chapter_number") or 1),
            title=str(data.get("title") or ""),
            cast=cast,
            lines=lines,
            used_decision_gate=bool(data.get("used_decision_gate", False)),
        )


# ---------------------------------------------------------------------------
# Voice Casting Helpers
# ---------------------------------------------------------------------------


def _get_field(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _normalize_gender(raw_gender: Any, hint_text: str = "") -> str:
    val = str(raw_gender or "").strip().lower()
    if val in {"女", "female", "f", "woman", "girl", "女性"} or "女" in val:
        return "female"
    if val in {"男", "male", "m", "man", "boy", "男性"} or "男" in val:
        return "male"
    if any(k in hint_text for k in ("女主", "少女", "姑娘", "师姐", "师妹", "公主", "皇后", "小姐", "夫人", "女侠")):
        return "female"
    if any(k in hint_text for k in ("男主", "少年", "公子", "大侠", "长老", "宗主", "将军", "师兄", "师弟", "皇帝")):
        return "male"
    return "male"


def _parse_age(raw_age: Any) -> int | None:
    if isinstance(raw_age, (int, float)):
        return int(raw_age)
    m = re.search(r"(\d{1,3})", str(raw_age or ""))
    return int(m.group(1)) if m else None


def _build_role_hint(char: Any) -> str:
    parts: list[str] = []
    role = str(_get_field(char, "role", "") or "").strip()
    age = _get_field(char, "age", "")
    personality = _get_field(char, "personality", "")
    if isinstance(personality, dict):
        traits = personality.get("traits") or personality.get("core_traits") or []
        if isinstance(traits, list):
            personality = "、".join(str(t) for t in traits[:3])
        else:
            personality = str(personality.get("summary") or "")
    elif isinstance(personality, list):
        personality = "、".join(str(t) for t in personality[:3])
    else:
        personality = str(personality or "").strip()

    if role:
        parts.append(role)
    if age not in ("", None):
        parts.append(f"{age}岁" if str(age).isdigit() else str(age))
    if personality:
        parts.append(personality[:24])
    return " · ".join(parts)[:48]


def _pick_preferred_voice(
    gender: str,
    age: int | None,
    hint: str,
    used_voices: set[str],
    rr_idx: int,
) -> str:
    pool = _FEMALE_CHARACTER_VOICES if gender == "female" else _MALE_CHARACTER_VOICES

    preferred: str | None = None
    if gender == "female":
        if (age is not None and age <= 18) or any(k in hint for k in ("少女", "娇俏", "活泼", "机灵", "师妹", "萝莉")):
            preferred = "zh-CN-XiaoyiNeural"
        elif any(k in hint for k in ("豪爽", "大嗓门", "幽默", "粗犷", "爽朗", "泼辣")):
            preferred = "zh-CN-liaoning-XiaobeiNeural"
        elif any(k in hint for k in ("侠女", "干练", "冷艳", "杀手", "女帝", "将军", "高冷", "强势")):
            preferred = "zh-CN-shaanxi-XiaoniNeural"
        else:
            preferred = "zh-CN-XiaoxiaoNeural"
    else:
        if (age is not None and age <= 19) or any(k in hint for k in ("少年", "年轻", "稚气", "小厮", "师弟", "学徒")):
            preferred = "zh-CN-YunxiaNeural"
        elif (age is not None and age >= 40) or any(k in hint for k in ("长老", "宗主", "老者", "皇帝", "谋士", "权谋", "反派", "掌门", "师父", "大人")):
            preferred = "zh-CN-YunyangNeural"
        else:
            preferred = "zh-CN-YunjianNeural"

    if preferred and preferred not in used_voices:
        return preferred

    # 优先选同性别池中尚未被分配的音色
    for v in pool:
        if v not in used_voices:
            return v

    # 池子用满后按轮询循环，尽量错开
    return pool[rr_idx % len(pool)]


def assign_voices(
    characters: list[dict[str, Any]],
    custom_cast: dict[str, str] | None = None,
) -> list[VoiceCastEntry]:
    """为旁白与小说角色自动分配差异化中文神经音色。"""
    custom = {
        str(k).strip(): str(v).strip()
        for k, v in (custom_cast or {}).items()
        if str(k).strip() and str(v).strip()
    }

    narrator_voice = custom.get(NARRATOR_SPEAKER, DEFAULT_NARRATOR_VOICE)
    cast: list[VoiceCastEntry] = [
        VoiceCastEntry(
            character=NARRATOR_SPEAKER,
            gender="male",
            voice=narrator_voice,
            role_hint="旁白叙述",
        )
    ]
    seen_names: set[str] = {NARRATOR_SPEAKER}
    used_voices: set[str] = {narrator_voice}

    male_rr = 0
    female_rr = 0

    for char in characters or []:
        name = str(_get_field(char, "name", "") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)

        role_hint = _build_role_hint(char)
        gender = _normalize_gender(_get_field(char, "gender", ""), role_hint)
        age = _parse_age(_get_field(char, "age", None))

        if name in custom:
            voice = custom[name]
        else:
            rr = female_rr if gender == "female" else male_rr
            voice = _pick_preferred_voice(gender, age, role_hint, used_voices, rr)
            if gender == "female":
                female_rr += 1
            else:
                male_rr += 1

        used_voices.add(voice)
        cast.append(
            VoiceCastEntry(
                character=name,
                gender=gender,
                voice=voice,
                role_hint=role_hint or "角色",
            )
        )

    # 补充 custom_cast 中额外指定的角色名
    for extra_name, extra_voice in custom.items():
        if extra_name not in seen_names:
            seen_names.add(extra_name)
            cast.append(
                VoiceCastEntry(
                    character=extra_name,
                    gender="unknown",
                    voice=extra_voice,
                    role_hint="自定义配音",
                )
            )

    return cast


# ---------------------------------------------------------------------------
# Dialogue Parsing & Attribution
# ---------------------------------------------------------------------------

# 匹配中文引号对白（支持 “...”, 「...」, 『...』）
_QUOTE_RE = re.compile(r"“([^”]+)”|「([^」]+)」|『([^』]+)』")
_HAS_WORD_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

_SPEECH_VERBS = (
    "怒喝", "喝道", "冷笑", "讥笑", "嘲讽", "嗤笑", "笑道", "大笑", "苦笑",
    "低声", "沉声", "厉声", "轻声", "颤声", "冷声", "淡淡", "缓声", "高声",
    "说道", "问道", "答道", "回道", "叹道", "吼道", "叫道", "喊道", "骂道",
    "哭道", "惊呼", "嘶吼", "咆哮", "喃喃", "开口", "打断", "接话", "插嘴",
    "催促", "警告", "恳求", "哀求", "质问", "反问", "追问", "交代", "吩咐",
    "道", "说", "问", "喊", "喝", "吼", "叹", "笑",
)
_SPEECH_VERBS_PATTERN = "|".join(sorted(_SPEECH_VERBS, key=len, reverse=True))

_EMOTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "angry": (
        "怒", "暴怒", "怒喝", "厉声", "咆哮", "嘶吼", "喝骂", "咬牙", "拍案",
        "滚", "找死", "混账", "放肆", "住口", "岂有此理", "休想", "杀了他", "竟敢",
    ),
    "sarcastic": (
        "冷笑", "讥笑", "嘲讽", "嗤笑", "讽刺", "阴阳怪气", "不屑", "哼",
        "呵呵", "可笑", "就凭你", "不自量力", "真有意思", "装什么",
    ),
    "fearful": (
        "颤声", "发抖", "惊恐", "恐惧", "害怕", "求饶", "饶命", "别杀我",
        "救命", "脸色惨白", "哆嗦", "惊呼", "骇然", "完了", "不要过来",
    ),
    "sad": (
        "哽咽", "哭", "泪", "悲伤", "悲痛", "叹息", "叹道", "低落", "苦笑",
        "黯然", "对不起", "可惜", "永别", "痛哭", "心痛", "绝望",
    ),
    "excited": (
        "大喜", "兴奋", "激动", "惊喜", "欢呼", "哈哈", "太好了", "成了",
        "终于", "成功了", "爽", "痛快", "妙极", "绝妙",
    ),
}


def _has_meaningful_text(text: str) -> bool:
    return bool(_HAS_WORD_CHAR_RE.search(text or ""))


def _detect_emotion_by_rules(cue_text: str, dialogue_text: str) -> str:
    """结合引号前后动作描写与台词本身做确定性情绪判定。"""
    scores: dict[str, int] = {k: 0 for k in _EMOTION_KEYWORDS}

    for emotion, keywords in _EMOTION_KEYWORDS.items():
        for kw in keywords:
            if kw in cue_text:
                scores[emotion] += 3  # 旁白提示词权重更高
            if kw in dialogue_text:
                scores[emotion] += 2

    # 感叹号密集偏向 angry / excited
    excl_count = dialogue_text.count("！") + dialogue_text.count("!")
    if excl_count >= 2:
        if scores["excited"] > scores["angry"]:
            scores["excited"] += 1
        else:
            scores["angry"] += 1

    best_emotion = "calm"
    best_score = 0
    for emotion in ("angry", "sarcastic", "fearful", "sad", "excited"):
        if scores[emotion] > best_score:
            best_score = scores[emotion]
            best_emotion = emotion
    return best_emotion


def _attribute_speaker_by_rules(
    before_text: str,
    after_text: str,
    known_names: list[str],
    last_speaker: str | None,
    recent_mentioned: list[str],
) -> tuple[str, float]:
    """确定性中文台词说话人归属。"""
    if not known_names:
        return NARRATOR_SPEAKER, 0.5

    # 按长度降序避免短名抢先匹配长名前缀
    sorted_names = sorted(known_names, key=len, reverse=True)
    names_pat = "|".join(re.escape(n) for n in sorted_names)

    # 1. 引号前 45 字内出现「角色名 + 动作/说话动词」
    pre_window = before_text[-45:]
    pre_verb_re = re.compile(
        rf"({names_pat})[^。！？\n]{{0,18}}(?:{_SPEECH_VERBS_PATTERN})"
    )
    matches = list(pre_verb_re.finditer(pre_window))
    if matches:
        return matches[-1].group(1), 0.88

    # 2. 引号后 30 字内紧接「角色名 + 说话动词」（如：“走吧。”林默沉声道。）
    post_window = after_text[:30]
    post_verb_re = re.compile(
        rf"^[\s，,、]*({names_pat})[^。！？\n]{{0,14}}(?:{_SPEECH_VERBS_PATTERN})"
    )
    m_post = post_verb_re.search(post_window)
    if m_post:
        return m_post.group(1), 0.86

    # 3. 引号前 28 字内最近出现的已知角色名
    pre_near = before_text[-28:]
    near_hits: list[tuple[int, str]] = []
    for n in sorted_names:
        idx = pre_near.rfind(n)
        if idx >= 0:
            near_hits.append((idx, n))
    if near_hits:
        near_hits.sort(key=lambda x: x[0])
        return near_hits[-1][1], 0.74

    # 4. 引号后 20 字内出现的角色名
    post_near = after_text[:20]
    post_hits: list[tuple[int, str]] = []
    for n in sorted_names:
        idx = post_near.find(n)
        if idx >= 0:
            post_hits.append((idx, n))
    if post_hits:
        post_hits.sort(key=lambda x: x[0])
        return post_hits[0][1], 0.70

    # 5. 无主语连续对话：在最近出场的两个角色间交替推断
    distinct_recent: list[str] = []
    for n in reversed(recent_mentioned):
        if n not in distinct_recent:
            distinct_recent.append(n)
        if len(distinct_recent) >= 2:
            break

    if last_speaker and last_speaker != NARRATOR_SPEAKER and len(distinct_recent) >= 2:
        for cand in distinct_recent:
            if cand != last_speaker:
                return cand, 0.58

    if distinct_recent:
        return distinct_recent[0], 0.55

    return NARRATOR_SPEAKER, 0.50


def _build_candidate_speakers(characters: list[dict[str, Any]]) -> dict[str, str]:
    candidates: dict[str, str] = {}
    for char in characters or []:
        name = str(_get_field(char, "name", "") or "").strip()
        if not name or name == NARRATOR_SPEAKER:
            continue
        hint = _build_role_hint(char)
        candidates[name] = hint or f"小说角色 {name}"
    candidates[NARRATOR_SPEAKER] = "旁白叙述、无具体说话人或群体杂音"
    return candidates


def parse_chapter_to_script(
    chapter_text: str,
    characters: list[dict[str, Any]],
    *,
    novel_id: str = "",
    chapter_number: int = 1,
    title: str = "",
    decision_gate: Any | None = None,
    custom_cast: dict[str, str] | None = None,
) -> AudioDramaScript:
    """将中文小说章节解析为多角色广播剧台本（支持 d1-2B 与离线规则自动降级）。"""
    cast = assign_voices(characters, custom_cast=custom_cast)
    cast_voice_map: dict[str, str] = {c.character: c.voice for c in cast}
    known_names = [c.character for c in cast if c.character != NARRATOR_SPEAKER]
    candidate_speakers = _build_candidate_speakers(characters)

    paragraphs = [
        p.strip()
        for p in re.split(r"\n+", (chapter_text or "").strip())
        if p.strip()
    ]

    lines: list[DramaLine] = []
    used_decision_gate = False
    last_dialogue_speaker: str | None = None
    recent_mentioned: list[str] = []
    extra_rr = 0

    def _ensure_speaker_voice(speaker_name: str) -> str:
        nonlocal extra_rr
        if speaker_name in cast_voice_map:
            return cast_voice_map[speaker_name]
        voice = _MALE_CHARACTER_VOICES[extra_rr % len(_MALE_CHARACTER_VOICES)]
        extra_rr += 1
        cast_voice_map[speaker_name] = voice
        cast.append(
            VoiceCastEntry(
                character=speaker_name,
                gender="unknown",
                voice=voice,
                role_hint="动态识别角色",
            )
        )
        return voice

    for p_idx, para in enumerate(paragraphs):
        # 更新最近提及角色（用于省略主语对话的交替推断）
        for name in known_names:
            if name in para:
                recent_mentioned.append(name)
        if len(recent_mentioned) > 12:
            recent_mentioned = recent_mentioned[-12:]

        prev_para_tail = paragraphs[p_idx - 1][-120:] if p_idx > 0 else ""
        next_para_head = paragraphs[p_idx + 1][:120] if p_idx + 1 < len(paragraphs) else ""

        matches = list(_QUOTE_RE.finditer(para))
        if not matches:
            if _has_meaningful_text(para):
                prosody = EMOTION_PROSODY["calm"]
                lines.append(
                    DramaLine(
                        index=len(lines),
                        kind="narration",
                        speaker=NARRATOR_SPEAKER,
                        text=para,
                        emotion="calm",
                        voice=cast_voice_map[NARRATOR_SPEAKER],
                        rate=prosody["rate"],
                        pitch=prosody["pitch"],
                        confidence=1.0,
                    )
                )
            continue

        cursor = 0
        for m in matches:
            # 1. 引号前的旁白
            before_seg = para[cursor : m.start()].strip()
            if _has_meaningful_text(before_seg):
                prosody = EMOTION_PROSODY["calm"]
                lines.append(
                    DramaLine(
                        index=len(lines),
                        kind="narration",
                        speaker=NARRATOR_SPEAKER,
                        text=before_seg,
                        emotion="calm",
                        voice=cast_voice_map[NARRATOR_SPEAKER],
                        rate=prosody["rate"],
                        pitch=prosody["pitch"],
                        confidence=1.0,
                    )
                )

            # 2. 引号内对白
            dialogue_text = (m.group(1) or m.group(2) or m.group(3) or "").strip()
            cursor = m.end()
            if not _has_meaningful_text(dialogue_text):
                continue

            before_full = para[: m.start()]
            after_full = para[m.end() :]
            cue_window = before_full[-30:] + " " + after_full[:30]

            speaker: str | None = None
            emotion: str | None = None
            confidence: float = 0.7

            # 优先走原生 System One (d1-2B)
            if decision_gate is not None and hasattr(decision_gate, "classify_dialogue_line"):
                ctx_parts = []
                if prev_para_tail:
                    ctx_parts.append(f"[上文] {prev_para_tail}")
                ctx_parts.append(f"[当前段] {para}")
                if next_para_head:
                    ctx_parts.append(f"[下文] {next_para_head}")
                ctx_parts.append(f"[待判定台词] “{dialogue_text}”")
                ctx = "\n".join(ctx_parts)
                try:
                    dg_res = decision_gate.classify_dialogue_line(ctx, candidate_speakers)
                    if isinstance(dg_res, dict) and dg_res.get("speaker"):
                        raw_sp = str(dg_res["speaker"]).strip()
                        raw_em = str(dg_res.get("emotion") or "calm").strip().lower()
                        if raw_sp in candidate_speakers:
                            speaker = raw_sp
                            emotion = raw_em if raw_em in VALID_EMOTIONS else "calm"
                            sp_conf = float(dg_res.get("speaker_confidence", 0.8))
                            confidence = max(0.0, min(1.0, sp_conf))
                            used_decision_gate = True
                        else:
                            log.debug(
                                "decision_gate 返回未在候选列表中的说话人 %r，回退规则归属",
                                raw_sp,
                            )
                except Exception as exc:
                    log.warning("decision_gate.classify_dialogue_line 失败，回退规则归属: %s", exc)

            # 确定性中文规则兜底
            if not speaker:
                speaker, confidence = _attribute_speaker_by_rules(
                    before_text=before_full,
                    after_text=after_full,
                    known_names=known_names,
                    last_speaker=last_dialogue_speaker,
                    recent_mentioned=recent_mentioned,
                )
            if not emotion or emotion not in VALID_EMOTIONS:
                emotion = _detect_emotion_by_rules(cue_window, dialogue_text)

            voice = _ensure_speaker_voice(speaker)
            prosody = EMOTION_PROSODY.get(emotion, EMOTION_PROSODY["calm"])

            lines.append(
                DramaLine(
                    index=len(lines),
                    kind="dialogue",
                    speaker=speaker,
                    text=dialogue_text,
                    emotion=emotion,
                    voice=voice,
                    rate=prosody["rate"],
                    pitch=prosody["pitch"],
                    confidence=confidence,
                )
            )
            if speaker != NARRATOR_SPEAKER:
                last_dialogue_speaker = speaker

        # 3. 段落尾部残余旁白
        tail_seg = para[cursor:].strip()
        if _has_meaningful_text(tail_seg):
            prosody = EMOTION_PROSODY["calm"]
            lines.append(
                DramaLine(
                    index=len(lines),
                    kind="narration",
                    speaker=NARRATOR_SPEAKER,
                    text=tail_seg,
                    emotion="calm",
                    voice=cast_voice_map[NARRATOR_SPEAKER],
                    rate=prosody["rate"],
                    pitch=prosody["pitch"],
                    confidence=1.0,
                )
            )

    return AudioDramaScript(
        novel_id=novel_id,
        chapter_number=chapter_number,
        title=title or f"第{chapter_number}章",
        cast=cast,
        lines=lines,
        used_decision_gate=used_decision_gate,
    )


# ---------------------------------------------------------------------------
# Audio Synthesis & FFmpeg Rendering
# ---------------------------------------------------------------------------


async def _edge_tts_synthesize_line(line: DramaLine, seg_path: Path) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(
        text=line.text,
        voice=line.voice or DEFAULT_NARRATOR_VOICE,
        rate=line.rate or "+0%",
        pitch=line.pitch or "+0Hz",
    )
    await communicate.save(str(seg_path))


_MACOS_SAY_VOICE_MAP: dict[str, str] = {
    "zh-CN-YunxiNeural": "Reed (中文（中国大陆）)",
    "zh-CN-YunjianNeural": "Eddy (中文（中国大陆）)",
    "zh-CN-YunyangNeural": "Grandpa (中文（中国大陆）)",
    "zh-CN-YunxiaNeural": "Reed (中文（中国大陆）)",
    "zh-CN-XiaoxiaoNeural": "Tingting",
    "zh-CN-XiaoyiNeural": "Flo (中文（中国大陆）)",
    "zh-CN-liaoning-XiaobeiNeural": "Grandma (中文（中国大陆）)",
    "zh-CN-shaanxi-XiaoniNeural": "Meijia",
}


def _macos_say_fallback(line: DramaLine, seg_path: Path) -> bool:
    """当 edge-tts 断网或 403 时，在 macOS 上自动降级至系统自带多音色离线语音。"""
    import shutil

    if shutil.which("say") is None:
        return False
    voice = _MACOS_SAY_VOICE_MAP.get(line.voice or DEFAULT_NARRATOR_VOICE, "Tingting")
    aiff_path = seg_path.with_suffix(".aiff")
    proc = subprocess.run(
        ["say", "-v", voice, "-o", str(aiff_path), "--", line.text],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0 or not aiff_path.exists() or aiff_path.stat().st_size == 0:
        # 某些精简系统未安装扩展音色，回退默认中文语音
        proc2 = subprocess.run(
            ["say", "-o", str(aiff_path), "--", line.text],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if proc2.returncode != 0 or not aiff_path.exists() or aiff_path.stat().st_size == 0:
            aiff_path.unlink(missing_ok=True)
            return False

    afconvert_bin = "/usr/bin/afconvert" if Path("/usr/bin/afconvert").is_file() else shutil.which("afconvert")
    if afconvert_bin:
        wav_path = seg_path.with_suffix(".wav")
        conv = subprocess.run(
            [afconvert_bin, "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(aiff_path), str(wav_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if conv.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 0:
            aiff_path.unlink(missing_ok=True)
            wav_path.replace(seg_path)
            return True
        wav_path.unlink(missing_ok=True)

    aiff_path.replace(seg_path)
    return True


def _rate_to_speed(rate: str | None) -> float:
    """将 Edge TTS 百分比语速（如 '+15%' / '-12%'）换算为倍率 speed（1.15 / 0.88）。"""
    raw = str(rate or "+0%").strip()
    m = re.fullmatch(r"([+-]?\d{1,3})%", raw)
    if not m:
        return 1.0
    pct = int(m.group(1))
    return max(0.25, min(4.0, round(1.0 + pct / 100.0, 4)))


def _infer_novel_dir_from_output(output_mp3: Path) -> Path | None:
    """当输出文件位于 ``{novel_dir}/audio_drama/...`` 时自动推导小说目录边界。"""
    parent = Path(output_mp3).parent
    if parent.name == "audio_drama":
        return parent.parent
    return None


def _validate_script_reference_audios(
    script: AudioDramaScript,
    novel_dir: Path | None,
) -> None:
    """渲染前校验台本中所有 ``reference_audio`` 路径边界，严防越权读取宿主机文件。"""
    from src.tts.custom_voice_provider import (
        ALLOWED_VOICE_REF_EXTENSIONS,
        resolve_safe_reference_audio_path,
    )

    for line in script.lines:
        raw_ref = line.reference_audio
        if not raw_ref or not str(raw_ref).strip():
            continue
        if novel_dir is not None:
            resolve_safe_reference_audio_path(raw_ref, novel_dir, must_exist=False)
        else:
            raw_str = str(raw_ref).strip()
            if "\x00" in raw_str:
                raise ValueError(f"非法的参考音频路径: {raw_ref!r}")
            cand = Path(raw_str)
            if ".." in cand.parts:
                raise ValueError(f"参考音频路径不允许包含 '..' 穿越段: {raw_ref!r}")
            if cand.expanduser().is_symlink():
                raise ValueError(f"参考音频路径不允许为符号链接: {raw_ref!r}")
            if cand.suffix.lower() not in ALLOWED_VOICE_REF_EXTENSIONS:
                raise ValueError(
                    f"不支持的参考音频格式 {cand.suffix!r}，仅允许: "
                    f"{', '.join(sorted(ALLOWED_VOICE_REF_EXTENSIONS))}"
                )


def _default_tts_synthesize(
    line: DramaLine,
    seg_path: Path,
    *,
    novel_dir: Path | None = None,
) -> None:
    """优先走自定义外部 TTS / 语音克隆；未启用或失败时回退 edge-tts 与 macOS 离线 say。"""
    eff_novel_dir = Path(novel_dir) if novel_dir is not None else _CURRENT_NOVEL_DIR.get()
    try:
        from src.tts.custom_voice_provider import (
            ALLOWED_VOICE_REF_EXTENSIONS,
            load_configured_custom_tts,
            resolve_safe_reference_audio_path,
            synthesize_with_custom_provider,
        )

        custom_cfg = load_configured_custom_tts()
        if custom_cfg is not None:
            ref_audio_path: Path | None = None
            if line.reference_audio and str(line.reference_audio).strip():
                if eff_novel_dir is not None:
                    resolved_ref = resolve_safe_reference_audio_path(
                        line.reference_audio, eff_novel_dir, must_exist=False
                    )
                    if resolved_ref is not None and resolved_ref.is_file():
                        ref_audio_path = resolved_ref
                else:
                    cand_ref = Path(line.reference_audio)
                    if ".." in cand_ref.parts or cand_ref.expanduser().is_symlink():
                        raise ValueError(
                            f"非法的参考音频路径: {line.reference_audio!r}"
                        )
                    if (
                        cand_ref.is_file()
                        and cand_ref.suffix.lower() in ALLOWED_VOICE_REF_EXTENSIONS
                    ):
                        ref_audio_path = cand_ref
            ok = synthesize_with_custom_provider(
                line.text,
                seg_path,
                config=custom_cfg,
                voice=line.voice or DEFAULT_NARRATOR_VOICE,
                speed=_rate_to_speed(line.rate),
                reference_audio=ref_audio_path,
                reference_text=line.reference_audio_text or "",
                novel_dir=eff_novel_dir,
            )
            if ok and seg_path.is_file() and seg_path.stat().st_size > 0:
                return
            log.warning(
                "自定义 TTS (%s) 合成未成功，自动回退 edge-tts / 系统离线语音",
                custom_cfg.provider,
            )
    except ValueError:
        raise
    except Exception as exc:
        log.warning("自定义 TTS 调用异常（%s），自动回退默认语音引擎", exc)

    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(asyncio.run, _edge_tts_synthesize_line(line, seg_path))
                future.result()
        else:
            asyncio.run(_edge_tts_synthesize_line(line, seg_path))
    except Exception as exc:
        if _macos_say_fallback(line, seg_path):
            log.warning("edge-tts 合成失败（%s），已自动降级为 macOS 离线语音", exc)
            return
        raise


def _run_ffmpeg(args: list[str], *, timeout: int = 180) -> None:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg 执行失败 ({proc.returncode}): {proc.stderr.strip()}")


def _probe_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=10)
        if proc.returncode == 0 and proc.stdout.strip():
            return float(proc.stdout.strip())
    except Exception:
        pass
    return 0.0


def _generate_silence_wav(path: Path, duration_sec: float) -> None:
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=24000:cl=mono",
            "-t",
            f"{duration_sec:.3f}",
            "-c:a",
            "pcm_s16le",
            str(path),
        ]
    )


def _normalize_to_wav(src_path: Path, dst_path: Path) -> None:
    _run_ffmpeg(
        [
            "-i",
            str(src_path),
            "-ar",
            "24000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(dst_path),
        ]
    )


def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def _fallback_concat_without_ffmpeg(
    rendered_segments: list[tuple[DramaLine, Path]],
    output_path: Path,
) -> float:
    """无 ffmpeg 时的纯 Python 兜底拼接：WAV 走 stdlib wave 精确插静音，MP3 走帧流顺序拼接。"""
    import wave

    first_head = rendered_segments[0][1].read_bytes()[:4]
    if first_head == b"RIFF":
        total_frames = 0
        framerate = 24000
        with wave.open(str(rendered_segments[0][1]), "rb") as w0:
            nchannels = w0.getnchannels()
            sampwidth = w0.getsampwidth()
            framerate = w0.getframerate() or 24000
        sil_switch = b"\x00" * (int(framerate * 0.320) * nchannels * sampwidth)
        sil_same = b"\x00" * (int(framerate * 0.160) * nchannels * sampwidth)
        with wave.open(str(output_path), "wb") as out_w:
            out_w.setnchannels(nchannels)
            out_w.setsampwidth(sampwidth)
            out_w.setframerate(framerate)
            for i, (line, seg_path) in enumerate(rendered_segments):
                if i > 0:
                    prev_speaker = rendered_segments[i - 1][0].speaker
                    sil = sil_same if line.speaker == prev_speaker else sil_switch
                    out_w.writeframes(sil)
                    total_frames += len(sil) // max(1, nchannels * sampwidth)
                with wave.open(str(seg_path), "rb") as rw:
                    frames = rw.readframes(rw.getnframes())
                    out_w.writeframes(frames)
                    total_frames += rw.getnframes()
        return total_frames / float(framerate)

    # MP3 等非 WAV 流直接顺序拼接
    with output_path.open("wb") as out_f:
        for _line, seg_path in rendered_segments:
            out_f.write(seg_path.read_bytes())
    return max(0.1, sum(max(0.2, len(line.text) * 0.18) for line, _ in rendered_segments))


def render_audio_drama(
    script: AudioDramaScript,
    output_mp3: Path,
    *,
    tts_fn: Callable[[DramaLine, Path], Any] | None = None,
    bgm_path: str | None = None,
    bgm_volume: float = 0.12,
    allowed_bgm_roots: Sequence[Path] | None = None,
    bgm_ducking: bool = True,
    novel_dir: Path | None = None,
) -> dict[str, Any]:
    """逐句合成并经 FFmpeg 拼接多角色广播剧 MP3（换人 320ms / 同人 160ms 静音，支持循环 BGM 混音；无 FFmpeg 时自动纯 Python 兜底）。"""
    import shutil

    output_mp3 = Path(output_mp3)
    output_mp3.parent.mkdir(parents=True, exist_ok=True)

    eff_novel_dir = (
        Path(novel_dir) if novel_dir is not None else _infer_novel_dir_from_output(output_mp3)
    )
    _validate_script_reference_audios(script, eff_novel_dir)

    valid_bgm: Path | None = None
    if bgm_path and str(bgm_path).strip():
        if allowed_bgm_roots is not None:
            roots = list(allowed_bgm_roots)
        else:
            inferred_novel_dir = eff_novel_dir or output_mp3.parent.parent
            roots = [
                output_mp3.parent,
                inferred_novel_dir / "bgm",
                inferred_novel_dir / "audio_drama",
                inferred_novel_dir.parent.parent / "assets" / "bgm",
            ]
        valid_bgm = resolve_safe_bgm_path(bgm_path, roots)

    synth_fn = tts_fn or _default_tts_synthesize
    has_ffmpeg = shutil.which("ffmpeg") is not None

    with tempfile.TemporaryDirectory(prefix="audio_drama_") as tmp:
        tmp_dir = Path(tmp)
        rendered_segments: list[tuple[DramaLine, Path]] = []

        novel_dir_token = _CURRENT_NOVEL_DIR.set(eff_novel_dir)
        try:
            for idx, line in enumerate(script.lines):
                if not (line.text or "").strip():
                    continue
                raw_seg = tmp_dir / f"raw_{idx:04d}.mp3"
                norm_wav = tmp_dir / f"norm_{idx:04d}.wav"
                try:
                    synth_fn(line, raw_seg)
                    if not raw_seg.exists() or raw_seg.stat().st_size == 0:
                        raise RuntimeError("合成产物为空")
                    if has_ffmpeg:
                        _normalize_to_wav(raw_seg, norm_wav)
                        rendered_segments.append((line, norm_wav))
                    else:
                        rendered_segments.append((line, raw_seg))
                except ValueError:
                    raise
                except Exception as exc:
                    log.warning(
                        "广播剧第 %d 句（%s）合成失败，已跳过: %s",
                        line.index,
                        line.speaker,
                        exc,
                    )
        finally:
            _CURRENT_NOVEL_DIR.reset(novel_dir_token)

        if not rendered_segments:
            raise RuntimeError("所有台词均合成失败或台本为空，无法导出广播剧音频")

        if not has_ffmpeg:
            log.info("未检测到 ffmpeg，启用纯 Python 音频拼接回退（忽略 BGM 混音）")
            tmp_out_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=output_mp3.parent,
                    prefix=f".{output_mp3.stem}_",
                    suffix=output_mp3.suffix or ".mp3",
                    delete=False,
                ) as tf:
                    tmp_out_path = Path(tf.name)
                duration_sec = _fallback_concat_without_ffmpeg(rendered_segments, tmp_out_path)
                os.replace(tmp_out_path, output_mp3)
                tmp_out_path = None
            finally:
                if tmp_out_path is not None:
                    tmp_out_path.unlink(missing_ok=True)
            size_bytes = output_mp3.stat().st_size if output_mp3.exists() else 0
            return {
                "audio_path": str(output_mp3),
                "line_count": len(rendered_segments),
                "duration_sec": round(duration_sec, 2),
                "size_bytes": size_bytes,
            }

        silence_switch = tmp_dir / "silence_320ms.wav"
        silence_same = tmp_dir / "silence_160ms.wav"
        _generate_silence_wav(silence_switch, 0.320)
        _generate_silence_wav(silence_same, 0.160)

        concat_entries: list[Path] = []
        for i, (line, wav_path) in enumerate(rendered_segments):
            if i > 0:
                prev_speaker = rendered_segments[i - 1][0].speaker
                pause_wav = silence_same if line.speaker == prev_speaker else silence_switch
                concat_entries.append(pause_wav)
            concat_entries.append(wav_path)

        concat_list = tmp_dir / "concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{_escape_concat_path(p)}'" for p in concat_entries) + "\n",
            encoding="utf-8",
        )

        voice_track_wav = tmp_dir / "voice_track.wav"
        _run_ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c",
                "copy",
                str(voice_track_wav),
            ]
        )

        tmp_out_mp3: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=output_mp3.parent,
                prefix=f".{output_mp3.stem}_",
                suffix=output_mp3.suffix or ".mp3",
                delete=False,
            ) as tf:
                tmp_out_mp3 = Path(tf.name)

            if valid_bgm is not None:
                vol = max(0.0, min(1.0, float(bgm_volume)))
                mixed_with_ducking = False
                if bgm_ducking:
                    duck_filter = (
                        "[0:a]asplit=2[voice_out][voice_sc];"
                        f"[1:a]aresample=24000,aformat=channel_layouts=mono,volume={vol:.3f}[bgm_raw];"
                        "[bgm_raw][voice_sc]sidechaincompress=threshold=0.03:ratio=6:attack=30:release=350[bgm_ducked];"
                        "[voice_out][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2[aout]"
                    )
                    try:
                        _run_ffmpeg(
                            [
                                "-i",
                                str(voice_track_wav),
                                "-stream_loop",
                                "-1",
                                "-i",
                                str(valid_bgm),
                                "-filter_complex",
                                duck_filter,
                                "-map",
                                "[aout]",
                                "-ar",
                                "24000",
                                "-ac",
                                "1",
                                "-c:a",
                                "libmp3lame",
                                "-b:a",
                                "128k",
                                str(tmp_out_mp3),
                            ]
                        )
                        mixed_with_ducking = True
                    except Exception as exc:
                        log.warning(
                            "BGM 自动闪避（sidechaincompress）不可用或执行失败，降级为普通 amix 混音: %s",
                            exc,
                        )
                if not mixed_with_ducking:
                    _run_ffmpeg(
                        [
                            "-i",
                            str(voice_track_wav),
                            "-stream_loop",
                            "-1",
                            "-i",
                            str(valid_bgm),
                            "-filter_complex",
                            (
                                f"[1:a]volume={vol:.3f},aresample=24000,aformat=channel_layouts=mono[bgm];"
                                "[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[out]"
                            ),
                            "-map",
                            "[out]",
                            "-ar",
                            "24000",
                            "-ac",
                            "1",
                            "-c:a",
                            "libmp3lame",
                            "-b:a",
                            "128k",
                            str(tmp_out_mp3),
                        ]
                    )
            else:
                _run_ffmpeg(
                    [
                        "-i",
                        str(voice_track_wav),
                        "-ar",
                        "24000",
                        "-ac",
                        "1",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        "128k",
                        str(tmp_out_mp3),
                    ]
                )
            os.replace(tmp_out_mp3, output_mp3)
            tmp_out_mp3 = None
        finally:
            if tmp_out_mp3 is not None:
                tmp_out_mp3.unlink(missing_ok=True)

    duration_sec = _probe_duration(output_mp3)
    size_bytes = output_mp3.stat().st_size if output_mp3.exists() else 0
    return {
        "audio_path": str(output_mp3),
        "line_count": len(rendered_segments),
        "duration_sec": round(duration_sec, 2),
        "size_bytes": size_bytes,
    }


__all__ = [
    "ALLOWED_BGM_EXTENSIONS",
    "AVAILABLE_ZH_VOICES",
    "DEFAULT_NARRATOR_VOICE",
    "EMOTION_PROSODY",
    "NARRATOR_SPEAKER",
    "VALID_EMOTIONS",
    "AudioDramaScript",
    "DramaLine",
    "VoiceCastEntry",
    "assign_voices",
    "parse_chapter_to_script",
    "render_audio_drama",
    "resolve_safe_bgm_path",
]
