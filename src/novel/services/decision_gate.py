"""System One 原生决策引擎（真·Jev 范式：LiquidAI/d1-2B + 标准 /v1/systemone 协议）。

核心架构原则（彻底告别通用生成模型强憋 <think> 模拟 A/B 选择题）：
1. **单次前向并发评估（Zero Output Tokens）**：
   一次 ``evaluate(state, questions)`` 即可对同一段上下文并行输出全部 ``noul``（布尔概率）、
   ``choice``（多路分类）、``score``（有序打分）与 ``text``（零生成 span 抽取）的校准结果，
   无需 A/B 槽位双跑消偏，短上下文 60–90ms，3,500 字整章 10 问并发仅 ~1.4s（Apple Silicon MPS fp16）。
2. **职责清晰分工（客观决策归 System One，主观文风归规则 + System Two）**：
   - AI 极简否定排比腔（``不是A，而是/更像B``、``没有A，只有B`` 等）与硬禁套话由 **0.1ms 确定性规则** 拦截并给出精确段落坐标；
   - 里程碑达成核验（抗中文否定陷阱）、写前桥段撞梗、角色客观状态（死亡/立场/伤势/地点）、
     审稿控制流路由（replan / line_edit / commit）、广播剧台词归属与情绪、用户意图路由由 **原生 d1-2B** 毫秒级拍板；
   - 深度文学审美与全章润色保留给 System Two 大模型（``LineEditor`` / ``Reviewer``）。
3. **双原生后端 + 无感降级**：
   - ``LocalD1DecisionBackend``：本机加载 ``LiquidAI/d1-2B``（自动发现 ``~/.cache/decision_models/d1-2B``），
     内置 ``transformers>=5.25`` ``kernels`` 兼容守卫与 MPS ``float16`` 加速；
   - ``SystemOneHTTPBackend``：对接标准 ``/v1/systemone`` HTTP 接口（如 Ollama ``clef-flash`` 或 TypeSafe Jev API）；
   - 未启用或加载失败时静默返回 ``None``，主流程零破坏。
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, Sequence

log = logging.getLogger("novel.decision_gate")

ZoneType = Literal["confident_pass", "uncertain", "confident_fail"]

_DEFAULT_MODEL = "LiquidAI/d1-2B"

_DEFAULT_HARD_BAN_CLICHES: tuple[str, ...] = (
    "内心翻涌",
    "莫名的力量",
    "嘴角勾起一抹",
    "深邃的眸子",
    "不可名状的",
)

_STOP_BIGRAMS: frozenset[str] = frozenset({
    "是否", "已经", "完成", "达成", "其中", "没有", "自己", "一个", "他们", "我们",
    "这个", "那个", "什么", "因为", "所以", "但是", "如果", "而且", "并且", "以及",
})


# ---------------------------------------------------------------------------
# Decision Result Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NoulDecision:
    """Jev Noul（布尔二元判定）结构化结果。"""

    verdict: bool
    prob_yes: float
    prob_no: float
    confidence: float
    zone: ZoneType
    latency_ms: float
    debiased: bool = False
    evidence_excerpt: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "verdict": self.verdict,
            "prob_yes": round(self.prob_yes, 4),
            "prob_no": round(self.prob_no, 4),
            "confidence": round(self.confidence, 4),
            "zone": self.zone,
            "latency_ms": round(self.latency_ms, 1),
        }
        if self.evidence_excerpt:
            d["evidence_excerpt"] = self.evidence_excerpt[:120]
        return d


@dataclass(frozen=True)
class ChoiceDecision:
    """Jev Choice（多路选择）结构化结果。"""

    best_index: int
    best_option: str
    probs: dict[str, float]
    confidence: float
    latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "best_index": self.best_index,
            "best_option": self.best_option,
            "probs": {k: round(v, 4) for k, v in self.probs.items()},
            "confidence": round(self.confidence, 4),
            "latency_ms": round(self.latency_ms, 1),
        }


@dataclass(frozen=True)
class ScoreDecision:
    """Jev Score（有序量表打分）结构化结果。"""

    expected_score: float
    scale: int
    probs: dict[int, float]
    latency_ms: float
    legend: dict[int, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "expected_score": round(self.expected_score, 3),
            "scale": self.scale,
            "probs": {k: round(v, 4) for k, v in self.probs.items()},
            "latency_ms": round(self.latency_ms, 1),
        }
        if self.legend:
            d["legend"] = self.legend
        return d


@dataclass(frozen=True)
class TextExtractDecision:
    """Jev Text Span 零生成抽取结果（适用于稀疏实体：地点/道具/金额/时间）。"""

    text: str | None
    found: float
    latency_ms: float
    span: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "text": self.text,
            "found": round(self.found, 4),
            "latency_ms": round(self.latency_ms, 1),
        }
        if self.span:
            d["span"] = self.span
        return d


@dataclass(frozen=True)
class FlaggedSpan:
    """定位到的具体问题区段（段落号 + 维度 + 原文摘录）。"""

    start_para: int
    end_para: int
    axis: str
    prob_yes: float
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "paras": f"{self.start_para}-{self.end_para}",
            "axis": self.axis,
            "prob_yes": round(self.prob_yes, 4),
            "excerpt": self.excerpt[:80],
        }


@dataclass(frozen=True)
class LineEditGateResult:
    """LineEditor 前置门控判定结果（含精准问题段落坐标）。"""

    should_edit: bool
    reason: str
    prose_decision: NoulDecision
    immersion_decision: NoulDecision
    total_latency_ms: float
    weak_axes: tuple[str, ...] = field(default_factory=tuple)
    flagged_spans: tuple[FlaggedSpan, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "should_edit": self.should_edit,
            "reason": self.reason,
            "prose": self.prose_decision.to_dict(),
            "immersion": self.immersion_decision.to_dict(),
            "weak_axes": list(self.weak_axes),
            "flagged_spans": [s.to_dict() for s in self.flagged_spans],
            "total_latency_ms": round(self.total_latency_ms, 1),
        }


@dataclass(frozen=True)
class ChecklistPrescreenResult:
    """Reviewer 11 项 Checklist 的原生单次前向并发预筛结果。"""

    items: dict[str, NoulDecision]
    passed_dimensions: tuple[str, ...]
    uncertain_dimensions: tuple[str, ...]
    failed_dimensions: tuple[str, ...]
    can_fast_approve: bool
    total_latency_ms: float
    diagnostic_notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed_dimensions": list(self.passed_dimensions),
            "uncertain_dimensions": list(self.uncertain_dimensions),
            "failed_dimensions": list(self.failed_dimensions),
            "can_fast_approve": self.can_fast_approve,
            "total_latency_ms": round(self.total_latency_ms, 1),
            "diagnostic_notes": list(self.diagnostic_notes),
            "items": {k: v.to_dict() for k, v in self.items.items()},
        }


@dataclass(frozen=True)
class CharacterStateCheck:
    """单次前向并发的角色客观状态核验结果（死亡 / 立场 / 伤势 / 地点）。"""

    character_name: str
    is_dead: bool
    prob_dead: float
    stance: str
    stance_confidence: float
    injury_level: int  # 0=无伤, 1=轻伤, 2=重伤濒死或死亡
    location: str | None
    latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "character_name": self.character_name,
            "is_dead": self.is_dead,
            "prob_dead": round(self.prob_dead, 4),
            "stance": self.stance,
            "stance_confidence": round(self.stance_confidence, 4),
            "injury_level": self.injury_level,
            "location": self.location,
            "latency_ms": round(self.latency_ms, 1),
        }


# ---------------------------------------------------------------------------
# Deterministic Micro-Slicers & 0.1ms AI Minimalism Detector
# ---------------------------------------------------------------------------


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n+", (text or "").strip()) if p.strip()]


def _compact_context(text: str, max_chars: int = 8000) -> str:
    """将文本压缩到 max_chars 内，超长时保留首段、中段锚点与尾段。"""
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    head_len = int(max_chars * 0.45)
    mid_len = int(max_chars * 0.20)
    tail_len = max_chars - head_len - mid_len - 24
    mid_start = max(head_len, (len(cleaned) - mid_len) // 2)
    return (
        f"{cleaned[:head_len]}\n...[略]...\n"
        f"{cleaned[mid_start:mid_start + mid_len]}\n...[略]...\n"
        f"{cleaned[-tail_len:]}"
    )


def _extract_cjk_bigrams(text: str) -> set[str]:
    """提取中文 2-gram 与英文词根，用于 0.1ms 证据段落召回。"""
    tokens: set[str] = set()
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", text or ""):
        for i in range(len(seg) - 1):
            bg = seg[i : i + 2]
            if bg not in _STOP_BIGRAMS:
                tokens.add(bg)
    for word in re.findall(r"[A-Za-z0-9_]{2,}", text or ""):
        tokens.add(word.lower())
    return tokens


def extract_evidence_snippet(
    chapter_text: str,
    query: str,
    *,
    chapter_summary: str | None = None,
    top_k: int = 3,
    max_chars: int = 550,
) -> str:
    """Retrieve-then-Judge 0.1ms 证据召回器：从整章中抽出与 query 最相关的段落。

    若命中长段落紧跟着一个短结果段（≤90 字，常见“铺垫半页+一句落地”反转），自动把下一段一并带上。
    """
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return (chapter_summary or "")[:max_chars]

    q_grams = _extract_cjk_bigrams(query)
    scored: list[tuple[float, int, str]] = []
    for idx, para in enumerate(paras):
        p_grams = _extract_cjk_bigrams(para)
        overlap = len(q_grams & p_grams) if q_grams else 0
        density = overlap / max(1.0, (len(para) ** 0.35))
        scored.append((overlap + density, idx, para))

    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen_indices: set[int] = set()
    for score, idx, _para in scored[: max(top_k, 1)]:
        if score > 0 or not chosen_indices:
            chosen_indices.add(idx)
            if idx + 1 < len(paras) and len(paras[idx + 1]) <= 90:
                chosen_indices.add(idx + 1)

    if len(chosen_indices) < 2 and len(paras) >= 2:
        chosen_indices.add(len(paras) - 1)

    parts: list[str] = []
    used = 0
    if chapter_summary:
        s_line = f"[本章摘要] {chapter_summary.strip()[:140]}"
        parts.append(s_line)
        used += len(s_line) + 1

    for idx in sorted(chosen_indices):
        chunk = f"[第{idx + 1}段] {paras[idx]}"
        if used + len(chunk) > max_chars and parts:
            remain = max_chars - used
            if remain > 60:
                parts.append(chunk[:remain])
            break
        parts.append(chunk)
        used += len(chunk) + 1

    return "\n".join(parts)[:max_chars]


def extract_seam_slice(
    prev_tail: str,
    chapter_text: str,
    *,
    prev_chars: int = 200,
    head_chars: int = 320,
) -> str:
    """章间接缝微切片：上章末 ~200 字 + 本章首 ~320 字。"""
    p_tail = (prev_tail or "").strip()[-prev_chars:]
    c_head = (chapter_text or "").strip()[:head_chars]
    return f"【上一章结尾】\n{p_tail}\n\n【本章开头】\n{c_head}"


def extract_ending_slice(chapter_text: str, chars: int = 380) -> str:
    """章末钩子微切片：仅取最后 ~380 字。"""
    return (chapter_text or "").strip()[-chars:]


def extract_character_focus_slice(
    chapter_text: str,
    character_cards: Sequence[str],
    *,
    max_chars: int = 600,
) -> tuple[str, list[str]]:
    """人物聚焦切片：匹配本章实际出场的角色档案 + 出场关键段落。"""
    paras = _split_paragraphs(chapter_text)
    if not character_cards:
        return _compact_context(chapter_text, max_chars), []

    active_cards: list[tuple[str, str]] = []
    for card in character_cards:
        card_str = str(card).strip()
        if not card_str:
            continue
        m = re.match(r"([^：:（(\s]{2,6})", card_str)
        name = m.group(1) if m else ""
        if name and name in chapter_text:
            active_cards.append((name, card_str[:70]))

    if not active_cards:
        return _compact_context(chapter_text, max_chars), []

    active_names = [n for n, _ in active_cards[:4]]
    header = "【本章出场角色档案】\n" + "\n".join(f"- {c}" for _, c in active_cards[:4])

    picked: list[str] = []
    seen_idx: set[int] = set()
    for name in active_names:
        hits = 0
        for idx, p in enumerate(paras):
            if name in p and idx not in seen_idx:
                seen_idx.add(idx)
                picked.append(f"[第{idx + 1}段] {p[:110]}")
                hits += 1
                if hits >= 2:
                    break

    body = "\n".join(picked) if picked else _compact_context(chapter_text, 280)
    combined = f"{header}\n\n【角色关键表现片段】\n{body}"
    return combined[:max_chars], active_names


def extract_prose_probe_chunks(
    chapter_text: str,
    *,
    chunk_chars: int = 380,
    max_chunks: int = 2,
) -> list[tuple[int, int, str]]:
    """文风微切片探针采样：精选最易暴露口语化/电报体碎段的 2 个微切片（每块 ~380 字）。"""
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return []

    def _build_chunk(start_idx: int) -> tuple[int, int, str]:
        buf: list[str] = []
        used = 0
        end_idx = start_idx
        for i in range(start_idx, len(paras)):
            p = paras[i]
            if buf and used + len(p) > chunk_chars:
                break
            buf.append(p[:chunk_chars] if not buf else p)
            used += len(p) + 1
            end_idx = i
            if used >= chunk_chars * 0.85:
                break
        return (start_idx + 1, end_idx + 1, "\n".join(buf))

    if len(paras) <= 4 or len(chapter_text) <= chunk_chars * 1.4:
        return [_build_chunk(0)]

    chosen_starts: list[int] = [0]
    best_risk_idx = len(paras) // 2
    best_risk_score = -1.0
    for i in range(1, max(2, len(paras) - 1)):
        p = paras[i]
        quote_cnt = p.count("“") + p.count('"') + p.count("「")
        short_bonus = 2.0 if len(p) < 28 else 0.0
        slang_bonus = 3.0 if re.search(r"(哎呀|老哥|妥妥|简直|无语|卧槽|绝了|麻了|牛逼|离谱)", p) else 0.0
        risk = quote_cnt * 1.2 + short_bonus + slang_bonus
        if risk > best_risk_score:
            best_risk_score = risk
            best_risk_idx = i
    if best_risk_idx not in chosen_starts:
        chosen_starts.append(best_risk_idx)

    chunks: list[tuple[int, int, str]] = []
    seen_ranges: set[tuple[int, int]] = set()
    for st in sorted(chosen_starts[:max_chunks]):
        c = _build_chunk(st)
        key = (c[0], c[1])
        if key not in seen_ranges:
            seen_ranges.add(key)
            chunks.append(c)
    return chunks


def extract_structural_digest_slice(
    chapter_text: str,
    *,
    chapter_goal: str = "",
    max_chars: int = 600,
) -> str:
    """结构与节奏微切片：本章目标 + 开端/中段/收束三点浓缩骨架。"""
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return chapter_goal[:max_chars]
    n = len(paras)
    head = "\n".join(paras[:2])[:180]
    mid = "\n".join(paras[n // 2 : n // 2 + 2])[:180] if n >= 4 else ""
    tail = "\n".join(paras[-2:])[:180] if n >= 3 else ""
    parts: list[str] = []
    if chapter_goal:
        parts.append(f"【本章任务目标】{chapter_goal[:110]}")
    parts.append(f"【开端】{head}")
    if mid:
        parts.append(f"【中段】{mid}")
    if tail:
        parts.append(f"【收束】{tail}")
    return "\n".join(parts)[:max_chars]


_AI_NEG_CONTRAST_RE = re.compile(
    r"(?:不是|并非|不像|不再是|并不是|并未|未曾|不曾|没|没有|不是在|不是去|不求|不靠|不问|不讲|不谈)"
    r"[^。！？\n]{1,22}[，、；]"
    r"(?:而是|却更像|更像|只是|不过是|恰恰是|反倒是|反而是|却是|倒像|才是|只剩|只有|唯有|偏偏|反倒|却)"
)
_AI_NO_ONLY_RE = re.compile(
    r"(?:没有|没了|不再有|毫无|未见|不见|并无|无须|不必)[^。！？\n]{1,18}[，、；](?:只有|只剩|唯有|尽是|全是|却有|反倒|倒是)"
)
_AI_I_DONT_ONLY_RE = re.compile(
    r"(?:我|他|她)不[^。！？\n]{1,12}[，、；](?:我|他|她)?只[^。！？\n]{1,12}"
)


def detect_ai_minimalist_tics(
    chapter_text: str,
    *,
    max_allowed: int = 2,
) -> list[FlaggedSpan]:
    """0.1ms 确定性检测“高级 AI 极简否定排比腔”与连续电报体碎段。

    专治模型过度“去口语化”后走向另一极端：满篇 ``不是A，而是/更像B``、``没有A，只有B``、
    ``并未/未曾……反倒……`` 否定对照，或连续 3+ 段极短冷硬电报体金句。
    """
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return []

    hits: list[FlaggedSpan] = []
    short_run_start: int | None = None
    short_run_len = 0

    for idx, p in enumerate(paras, start=1):
        m = (
            _AI_NEG_CONTRAST_RE.search(p)
            or _AI_NO_ONLY_RE.search(p)
            or _AI_I_DONT_ONLY_RE.search(p)
        )
        if m:
            hits.append(
                FlaggedSpan(
                    start_para=idx,
                    end_para=idx,
                    axis="ai_minimalism",
                    prob_yes=0.2,
                    excerpt=m.group(0)[:70],
                )
            )
        is_dialogue = p.startswith(("“", '"', "「", "『"))
        if len(p) <= 22 and not is_dialogue:
            if short_run_start is None:
                short_run_start = idx
            short_run_len += 1
        else:
            if short_run_len >= 3 and short_run_start is not None:
                hits.append(
                    FlaggedSpan(
                        start_para=short_run_start,
                        end_para=idx - 1,
                        axis="ai_staccato",
                        prob_yes=0.25,
                        excerpt=" / ".join(paras[short_run_start - 1 : idx - 1])[:70],
                    )
                )
            short_run_start = None
            short_run_len = 0

    if short_run_len >= 3 and short_run_start is not None:
        hits.append(
            FlaggedSpan(
                start_para=short_run_start,
                end_para=len(paras),
                axis="ai_staccato",
                prob_yes=0.25,
                excerpt=" / ".join(paras[short_run_start - 1 :])[:70],
            )
        )

    neg_hits = [h for h in hits if h.axis == "ai_minimalism"]
    staccato_hits = [h for h in hits if h.axis == "ai_staccato"]
    flagged: list[FlaggedSpan] = []
    if len(neg_hits) > max_allowed:
        flagged.extend(neg_hits)
    flagged.extend(staccato_hits)
    return flagged


def _classify_zone(prob_yes: float, pass_threshold: float, fail_threshold: float) -> ZoneType:
    if prob_yes >= pass_threshold:
        return "confident_pass"
    if prob_yes <= fail_threshold:
        return "confident_fail"
    return "uncertain"


_TRUSTED_LOCAL_D1_REPO_RE = re.compile(r"^LiquidAI/d1-[A-Za-z0-9._-]+$")
_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset({
    "169.254.169.254",
    "169.254.170.2",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "100.100.100.200",
    "fd00:ec2::254",
})


def _trusted_local_model_roots() -> tuple[Path, Path]:
    return (
        (Path.home() / ".cache" / "decision_models").resolve(),
        (Path.home() / ".cache" / "modelscope").resolve(),
    )


def validate_local_d1_model_id(model_id: str) -> str:
    """校验本地决策模型仓库名或本地路径，阻断任意远端 trust_remote_code RCE 与路径穿越。"""
    cleaned = str(model_id or "").strip()
    if not cleaned:
        raise ValueError("不受信任的本地决策模型路径或仓库名")

    # 1. 官方受信任仓库名白名单（如 LiquidAI/d1-2B），严禁包含 ..
    if ".." not in cleaned and _TRUSTED_LOCAL_D1_REPO_RE.fullmatch(cleaned):
        return cleaned

    # 2. 受控缓存根目录内的真实子目录（防符号链接/.. 穿越）
    try:
        resolved = Path(cleaned).expanduser().resolve()
    except Exception as exc:
        raise ValueError("不受信任的本地决策模型路径或仓库名") from exc

    for root in _trusted_local_model_roots():
        if resolved != root and resolved.is_relative_to(root):
            return str(resolved)

    raise ValueError("不受信任的本地决策模型路径或仓库名")


def validate_system_one_url(url: str) -> str:
    """校验 SystemOneHTTPBackend 远端地址，仅允许 http/https 并阻断云元数据与 link-local SSRF。"""
    cleaned = str(url or "").strip()
    if not cleaned:
        raise ValueError("SystemOne URL 不能为空")

    parsed = urllib.parse.urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"不受支持的 SystemOne URL 协议: {scheme or '<empty>'}（仅允许 http/https）")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("SystemOne URL 缺少合法主机名")

    if (
        hostname in _BLOCKED_METADATA_HOSTS
        or hostname.endswith(".metadata.google.internal")
        or hostname.endswith(".metadata.goog")
    ):
        raise ValueError(f"禁止访问云元数据地址: {hostname}")

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
            raise ValueError(f"禁止访问受限网络地址: {hostname}")

    return cleaned


def _resolve_local_model_path(model_id: str) -> str:
    """自动解析本地原生决策模型目录（优先 ~/.cache/decision_models/<short>）。"""
    validated = validate_local_d1_model_id(model_id)
    p = Path(validated).expanduser()
    if p.exists():
        resolved = p.resolve()
        for root in _trusted_local_model_roots():
            if resolved != root and resolved.is_relative_to(root):
                return str(resolved)
        raise ValueError("不受信任的本地决策模型路径或仓库名")

    short = validated.split("/")[-1]
    for root in _trusted_local_model_roots():
        cand = (root / short).resolve()
        if (
            cand != root
            and cand.is_relative_to(root)
            and cand.is_dir()
            and (cand / "config.json").exists()
            and list(cand.glob("*.safetensors"))
        ):
            return str(cand)
    return validated


def _patch_transformers_kernel_compat() -> None:
    """兼容 transformers>=5.25 + kernels>=0.19 在非 CUDA 设备对 d1-2B @use_kernelized_func 的校验。"""
    try:
        import transformers.integrations.hub_kernels as _hk
    except Exception:
        return
    orig = getattr(_hk, "use_kernelized_func", None)
    if orig is None or getattr(orig, "_d1_compat_patched", False):
        return

    def _safe_ukf(funcs: Any) -> Any:
        inner = orig(funcs)

        def _wrapped_dec(cls: Any) -> Any:
            try:
                return inner(cls)
            except ValueError:
                return cls

        return _wrapped_dec

    _safe_ukf._d1_compat_patched = True  # type: ignore[attr-defined]
    _hk.use_kernelized_func = _safe_ukf
    try:
        import transformers.modeling_utils as _mu

        if hasattr(_mu, "use_kernelized_func"):
            _mu.use_kernelized_func = _safe_ukf
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Backend Protocol (Native System One: Single Forward Pass, Multi-Question!)
# ---------------------------------------------------------------------------


class SystemOneBackend(Protocol):
    """原生 System One 决策后端协议：单次调用对一个 state 并发评估整组类型化问题。"""

    model_name: str

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Sequence[Any] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        """返回 ``(answers_dict, latency_ms)``。"""
        ...


# ---------------------------------------------------------------------------
# Backend 1: Local LiquidAI d1 (d1-2B) In-Process (MPS fp16 / CUDA bf16 / CPU)
# ---------------------------------------------------------------------------

_D1_MODEL_CACHE: dict[tuple[str, str, str], Any] = {}
_D1_INFER_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}
_D1_MODEL_LOCK = threading.Lock()


def _load_d1_model(
    model_id: str, device: str | None = None
) -> tuple[Any, str, threading.Lock]:
    """线程安全懒加载并缓存本地 LiquidAI d1 原生决策模型及对应并发推理锁。"""
    import torch
    from transformers import AutoModel

    _patch_transformers_kernel_compat()
    resolved = _resolve_local_model_path(model_id)

    if device is None or device == "auto":
        if torch.backends.mps.is_available():
            target_device = "mps"
        elif torch.cuda.is_available():
            target_device = "cuda"
        else:
            target_device = "cpu"
    else:
        target_device = device

    # 实测 Apple Silicon MPS 上 float16 比 bfloat16 快 ~20%，概率一致到小数点后 3 位
    if target_device == "mps":
        dtype = torch.float16
    elif target_device == "cuda":
        dtype = torch.bfloat16
    else:
        dtype = torch.float32

    cache_key = (resolved, target_device, str(dtype))
    with _D1_MODEL_LOCK:
        infer_lock = _D1_INFER_LOCKS.setdefault(cache_key, threading.Lock())
        if cache_key in _D1_MODEL_CACHE:
            return _D1_MODEL_CACHE[cache_key], target_device, infer_lock

        t0 = time.perf_counter()
        log.info(
            "加载原生 System One 决策模型: %s (device=%s, dtype=%s)",
            resolved, target_device, dtype,
        )
        model = AutoModel.from_pretrained(
            resolved,
            trust_remote_code=True,
            dtype=dtype,
        ).to(target_device)
        model.eval()
        _D1_MODEL_CACHE[cache_key] = model
        log.info("原生 System One 模型加载完成，耗时 %.2fs", time.perf_counter() - t0)
        return model, target_device, infer_lock


class LocalD1DecisionBackend:
    """进程内原生 LiquidAI d1 决策后端（默认 ``LiquidAI/d1-2B``，3.6GB，128K 上下文）。"""

    def __init__(
        self,
        model_name: str = _DEFAULT_MODEL,
        device: str = "auto",
        max_context_chars: int = 8000,
    ) -> None:
        self.model_name = validate_local_d1_model_id(model_name)
        self.device = device
        self.max_context_chars = max_context_chars
        self._model: Any = None
        self._resolved_device: str = "cpu"
        self._init_lock = threading.Lock()
        self._infer_lock: threading.Lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        with self._init_lock:
            if self._model is None:
                self._model, self._resolved_device, self._infer_lock = _load_d1_model(
                    self.model_name, device=self.device
                )

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Sequence[Any] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        import torch

        self._ensure_loaded()
        clean_state = (
            _compact_context(state, max_chars=self.max_context_chars)
            if isinstance(state, str)
            else state
        )
        t0 = time.perf_counter()
        with self._infer_lock:
            with torch.no_grad():
                if media is not None:
                    out = self._model.system_one(clean_state, questions, media=list(media))
                else:
                    out = self._model.system_one(clean_state, questions)
            if self._resolved_device == "mps":
                torch.mps.synchronize()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        answers = out.get("answers", out) if isinstance(out, dict) else {}
        try:
            from src.utils.usage_tracker import record_d1_usage

            record_d1_usage(
                model=self.model_name,
                latency_ms=elapsed_ms,
                intercepted=False,
                stage="system_one_eval",
                meta={"backend": "local_d1", "question_count": len(questions)},
            )
        except Exception:
            pass
        return answers, elapsed_ms


# ---------------------------------------------------------------------------
# Backend 2: Standard /v1/systemone HTTP Endpoint (Ollama clef-flash / Jev API)
# ---------------------------------------------------------------------------


class SystemOneHTTPBackend:
    """标准 ``/v1/systemone`` 协议后端（原生兼容 Ollama 0.35+ ``clef-flash`` 与 TypeSafe Jev API）。"""

    def __init__(
        self,
        model_name: str = "clef-flash",
        base_url: str = "http://localhost:11434/v1/systemone",
        api_key: str = "",
        timeout: float = 20.0,
        max_context_chars: int = 8000,
    ) -> None:
        self.model_name = model_name
        self.base_url = validate_system_one_url(base_url).rstrip("/")
        self.api_key = api_key
        self.timeout = float(timeout)
        self.max_context_chars = max_context_chars
        self._client_lock = threading.Lock()
        self._client: Any = None

    def _get_client(self) -> Any:
        import httpx

        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._client is None:
                self._client = httpx.Client(
                    timeout=httpx.Timeout(self.timeout, connect=min(5.0, self.timeout))
                )
        return self._client

    def close(self) -> None:
        with self._client_lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Sequence[Any] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        if media:
            raise NotImplementedError(
                "SystemOneHTTPBackend 暂不支持远端多模态图像质检，请使用 local_d1 后端"
            )

        clean_state = (
            _compact_context(state, max_chars=self.max_context_chars)
            if isinstance(state, str)
            else state
        )
        payload: dict[str, Any] = {
            "model": self.model_name,
            "state": clean_state,
            "questions": questions,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        client = self._get_client()
        t0 = time.perf_counter()
        resp = client.post(
            self.base_url,
            json=payload,
            headers=headers,
        )
        resp.raise_for_status()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        data = resp.json()
        answers = data.get("answers", data) if isinstance(data, dict) else {}
        try:
            from src.utils.usage_tracker import record_d1_usage

            record_d1_usage(
                model=self.model_name,
                latency_ms=elapsed_ms,
                intercepted=False,
                stage="system_one_eval",
                meta={"backend": "system_one_http", "question_count": len(questions)},
            )
        except Exception:
            pass
        return answers, elapsed_ms


# ---------------------------------------------------------------------------
# High-Level NovelDecisionGate (Native Single-Pass Multi-Question System One)
# ---------------------------------------------------------------------------


class NovelDecisionGate:
    """面向小说与全工坊的原生 System One（Jev 范式）决策门控器。

    核心能力：
    1. ``evaluate``               — 底层原生多问并发入口（一次前向同时返回全部问题校准结果）
    2. ``should_run_line_editor`` — 0.1ms AI 否定排比/套话嗅探 + 原生口语/电报体双问探针
    3. ``prescreen_checklist``    — 整章 1 次前向并发体检 + 0.1ms 确定性 AI 味融合
    4. ``verify_milestone``       — Retrieve-then-Judge 里程碑客观事实核对（抗中文否定陷阱）
    5. ``check_transition``       — 章间接缝微切片判定
    6. ``check_end_hook``         — 章末钩子判定
    7. ``check_beat_repetition``  — 开写前桥段撞梗拦截
    8. ``route_review_triage``    — 结构化审稿 issue 三路路由（replan / line_edit / commit）
    9. ``inspect_character_state``— 一状态并发角色体检（死亡 + 立场 + 伤势 + 零生成地点抽取）
    10. ``classify_dialogue_line``— 广播剧台词说话人归属 + 情绪双标签并发分类
    11. ``classify_user_intent``  — Agent Chat / 读者反馈意图百毫秒路由
    """

    def __init__(
        self,
        backend: SystemOneBackend,
        *,
        pass_threshold: float = 0.75,
        fail_threshold: float = 0.40,
        enable_line_edit_gate: bool = True,
        enable_reviewer_prescreen: bool = True,
        enable_milestone_gate: bool = True,
        allow_fast_skip_review: bool = False,
    ) -> None:
        self.backend = backend
        self.pass_threshold = pass_threshold
        self.fail_threshold = fail_threshold
        self.enable_line_edit_gate = enable_line_edit_gate
        self.enable_reviewer_prescreen = enable_reviewer_prescreen
        self.enable_milestone_gate = enable_milestone_gate
        self.allow_fast_skip_review = allow_fast_skip_review

    # ---- Raw Multi-Question Entry ----

    def evaluate(
        self,
        state: Any,
        questions: dict[str, dict[str, Any]],
        *,
        media: Sequence[Any] | None = None,
    ) -> tuple[dict[str, dict[str, Any]], float]:
        return self.backend.evaluate(state, questions, media=media)

    def _parse_noul(
        self,
        ans: dict[str, Any],
        latency_ms: float,
        *,
        pass_threshold: float | None = None,
        fail_threshold: float | None = None,
        evidence_excerpt: str = "",
    ) -> NoulDecision:
        p_th = self.pass_threshold if pass_threshold is None else pass_threshold
        f_th = self.fail_threshold if fail_threshold is None else fail_threshold
        prob_yes = max(0.0, min(1.0, float(ans.get("noul", 0.5))))
        prob_no = max(0.0, min(1.0, 1.0 - prob_yes))
        confidence = max(prob_yes, prob_no)
        zone = _classify_zone(prob_yes, p_th, f_th)
        return NoulDecision(
            verdict=prob_yes >= 0.5,
            prob_yes=prob_yes,
            prob_no=prob_no,
            confidence=confidence,
            zone=zone,
            latency_ms=latency_ms,
            debiased=False,
            evidence_excerpt=evidence_excerpt,
        )

    # ---- Jev Primitive 1: Noul ----

    def noul(
        self,
        context: str,
        question: str,
        *,
        positive_desc: str | None = None,
        negative_desc: str | None = None,
        pass_threshold: float | None = None,
        fail_threshold: float | None = None,
        evidence_excerpt: str = "",
    ) -> NoulDecision:
        q_spec: dict[str, Any] = {"type": "noul", "instructions": question}
        if positive_desc or negative_desc:
            q_spec["criteria"] = {
                "true": positive_desc or "是（明确满足）",
                "false": negative_desc or "否（未满足或明确否定）",
            }
        answers, ms = self.backend.evaluate(context, {"q": q_spec})
        return self._parse_noul(
            answers.get("q", {}),
            ms,
            pass_threshold=pass_threshold,
            fail_threshold=fail_threshold,
            evidence_excerpt=evidence_excerpt,
        )

    # ---- Jev Primitive 2: Choice ----

    def choice(
        self,
        context: str,
        question: str,
        options: Sequence[str] | dict[str, str],
    ) -> ChoiceDecision:
        if isinstance(options, dict):
            if not options:
                raise ValueError("options 不能为空")
            keys = list(options.keys())
            criteria = dict(options)
            display_map = {k: k for k in keys}
        else:
            opt_list = list(options)
            if not opt_list:
                raise ValueError("options 不能为空")
            keys = [f"opt_{i}" for i in range(len(opt_list))]
            criteria = {k: text for k, text in zip(keys, opt_list)}
            display_map = {k: text for k, text in zip(keys, opt_list)}

        answers, ms = self.backend.evaluate(
            context,
            {"q": {"type": "choice", "instructions": question, "criteria": criteria}},
        )
        ans = answers.get("q", {})
        raw_choice = str(ans.get("choice") or keys[0])
        if raw_choice not in keys:
            raw_choice = keys[0]
        best_idx = keys.index(raw_choice)
        raw_probs = ans.get("probabilities") or {}
        probs = {
            display_map[k]: float(raw_probs.get(k, 1.0 if k == raw_choice else 0.0))
            for k in keys
        }
        conf = float(ans.get("confidence", probs.get(display_map[raw_choice], 0.0)))
        return ChoiceDecision(
            best_index=best_idx,
            best_option=display_map[raw_choice],
            probs=probs,
            confidence=conf,
            latency_ms=ms,
        )

    # ---- Jev Primitive 3: Score ----

    def score(
        self,
        context: str,
        criterion: str,
        scale: int = 5,
        *,
        labels: Sequence[str] | None = None,
    ) -> ScoreDecision:
        if labels is not None:
            criteria = list(labels)
            scale = len(criteria)
        else:
            if not (2 <= scale <= 10):
                raise ValueError("scale 必须在 2..10 之间")
            criteria = [f"{i}分" for i in range(1, scale + 1)]

        answers, ms = self.backend.evaluate(
            context,
            {"q": {"type": "score", "instructions": criterion, "criteria": criteria}},
        )
        ans = answers.get("q", {})
        raw_probs = ans.get("probabilities") or {}
        legend_raw = ans.get("legend") or {}
        # d1-2B score 索引可能为 0-based（0..scale-1），统一映射为 1..scale 方便上游消费
        is_zero_based = "0" in legend_raw or "0" in raw_probs
        prob_map: dict[int, float] = {}
        legend: dict[int, str] = {}
        for i in range(scale):
            raw_k = str(i if is_zero_based else i + 1)
            prob_map[i + 1] = float(raw_probs.get(raw_k, 0.0))
            legend[i + 1] = str(legend_raw.get(raw_k, criteria[i]))

        total_p = sum(prob_map.values())
        if total_p > 0:
            expected = sum(val * (p / total_p) for val, p in prob_map.items())
        else:
            raw_s = float(ans.get("score", 0.0))
            expected = raw_s + 1.0 if is_zero_based else raw_s
        return ScoreDecision(
            expected_score=expected,
            scale=scale,
            probs=prob_map,
            latency_ms=ms,
            legend=legend,
        )

    # ---- Jev Primitive 4: Text Span Extraction ----

    def extract_text(self, context: str, instruction: str) -> TextExtractDecision:
        answers, ms = self.backend.evaluate(
            context,
            {"q": {"type": "text", "instructions": instruction}},
        )
        ans = answers.get("q", {})
        return TextExtractDecision(
            text=ans.get("text"),
            found=float(ans.get("found", 0.0)),
            latency_ms=ms,
            span=ans.get("span"),
        )

    # ---- Domain Gate 1: LineEditor Gate (0.1ms Deterministic + Native 2-Question Probe) ----

    def should_run_line_editor(
        self,
        chapter_text: str,
        *,
        style_anchor: str = "",
        hard_ban_phrases: Sequence[str] | None = None,
    ) -> LineEditGateResult:
        """LineEditor 前置门控：
        1. 0.1ms 确定性硬禁套话 + AI 极简否定排比腔（``不是A而是B`` / 连续碎段）守卫；
        2. 对精选 2 个高信号微切片，每次仅 1 次前向并发问 ``no_slang`` + ``rich_detail``。
        """
        paras = _split_paragraphs(chapter_text)
        ban_list = hard_ban_phrases if hard_ban_phrases is not None else _DEFAULT_HARD_BAN_CLICHES

        # 1) 0.1ms 硬禁 AI 套话守卫
        ban_spans: list[FlaggedSpan] = []
        ban_hits: list[str] = []
        for idx, p in enumerate(paras, start=1):
            hits_here = [ph for ph in ban_list if ph and ph in p]
            if hits_here:
                ban_hits.extend(hits_here)
                ban_spans.append(
                    FlaggedSpan(
                        start_para=idx,
                        end_para=idx,
                        axis="trope_overuse",
                        prob_yes=0.0,
                        excerpt=p[:80],
                    )
                )
        if ban_hits:
            uniq_hits = list(dict.fromkeys(ban_hits))
            fail_dec = NoulDecision(
                verdict=False, prob_yes=0.0, prob_no=1.0,
                confidence=1.0, zone="confident_fail", latency_ms=0.1,
            )
            return LineEditGateResult(
                should_edit=True,
                reason=f"命中 AI 硬禁套话({','.join(uniq_hits[:3])})，精准定位 {len(ban_spans)} 处段落",
                prose_decision=fail_dec,
                immersion_decision=fail_dec,
                total_latency_ms=0.1,
                weak_axes=("trope_overuse",),
                flagged_spans=tuple(ban_spans[:5]),
            )

        # 2) 0.1ms AI 极简否定排比腔 & 电报体碎段守卫（职责归确定性规则，弥补小模型盲区）
        minimalist_spans = detect_ai_minimalist_tics(chapter_text, max_allowed=2)
        if minimalist_spans:
            fail_dec = NoulDecision(
                verdict=False, prob_yes=0.20, prob_no=0.80,
                confidence=0.80, zone="confident_fail", latency_ms=0.1,
            )
            sample_quotes = " / ".join(s.excerpt[:18] for s in minimalist_spans[:3])
            return LineEditGateResult(
                should_edit=True,
                reason=f"检测到高频 AI 否定排比/电报腔({len(minimalist_spans)}处，如「{sample_quotes}」)，需舒展改写为自然活人语感",
                prose_decision=fail_dec,
                immersion_decision=NoulDecision(
                    verdict=True, prob_yes=0.85, prob_no=0.15,
                    confidence=0.85, zone="confident_pass", latency_ms=0.0,
                ),
                total_latency_ms=0.1,
                weak_axes=("ai_minimalism",),
                flagged_spans=tuple(minimalist_spans[:6]),
            )

        # 3) 原生 d1 单次前向双问探针（最多 2 块，共 2 次前向 ~160ms）
        chunks = extract_prose_probe_chunks(chapter_text, chunk_chars=380, max_chunks=2)
        if not chunks:
            ok_dec = NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0,
                confidence=1.0, zone="confident_pass", latency_ms=0.0,
            )
            return LineEditGateResult(
                should_edit=False,
                reason="文本为空，跳过精修",
                prose_decision=ok_dec,
                immersion_decision=ok_dec,
                total_latency_ms=0.0,
            )

        anchor_hint = f"（目标文风：{style_anchor[:50]}）" if style_anchor else ""
        questions = {
            "prose_register": {
                "type": "noul",
                "instructions": (
                    f"这段中文小说片段是否自然流畅、符合{anchor_hint or '小说叙事'}语境，"
                    "没有明显的现代网络段子腔、大白话口水话或出戏吐槽？"
                ),
            },
            "narrative_immersion": {
                "type": "noul",
                "instructions": (
                    "这段小说片段是否段落饱满、包含具体的动作或感官画面，"
                    "而非干瘪流水账或一行几个字的碎片化拼接？"
                ),
            },
        }

        worst_prose: NoulDecision | None = None
        worst_imm: NoulDecision | None = None
        flagged_spans: list[FlaggedSpan] = []
        total_ms = 0.0

        for start_p, end_p, chunk_txt in chunks:
            answers, ms = self.backend.evaluate(chunk_txt, questions)
            total_ms += ms
            p_dec = self._parse_noul(answers.get("prose_register", {}), ms)
            i_dec = self._parse_noul(answers.get("narrative_immersion", {}), 0.0)

            if worst_prose is None or p_dec.prob_yes < worst_prose.prob_yes:
                worst_prose = p_dec
            if worst_imm is None or i_dec.prob_yes < worst_imm.prob_yes:
                worst_imm = i_dec

            if p_dec.zone != "confident_pass":
                flagged_spans.append(
                    FlaggedSpan(
                        start_para=start_p,
                        end_para=end_p,
                        axis="prose_register",
                        prob_yes=p_dec.prob_yes,
                        excerpt=chunk_txt.splitlines()[0][:70],
                    )
                )
            if i_dec.zone != "confident_pass":
                flagged_spans.append(
                    FlaggedSpan(
                        start_para=start_p,
                        end_para=end_p,
                        axis="narrative_immersion",
                        prob_yes=i_dec.prob_yes,
                        excerpt=chunk_txt.splitlines()[0][:70],
                    )
                )

        assert worst_prose is not None and worst_imm is not None
        weak_axes: list[str] = []
        if worst_prose.zone != "confident_pass":
            weak_axes.append("prose_register")
        if worst_imm.zone != "confident_pass":
            weak_axes.append("narrative_immersion")

        should_edit = bool(weak_axes)
        if not should_edit:
            reason = (
                f"System One 原生探针全过({len(chunks)}块, {total_ms:.0f}ms, "
                f"min_prose={worst_prose.prob_yes:.2f}, min_imm={worst_imm.prob_yes:.2f})"
            )
            try:
                from src.utils.usage_tracker import record_d1_usage

                record_d1_usage(
                    model=getattr(self.backend, "model_name", _DEFAULT_MODEL),
                    latency_ms=total_ms,
                    intercepted=True,
                    stage="line_editor_skip",
                    meta={
                        "chunks": len(chunks),
                        "min_prose": round(worst_prose.prob_yes, 3),
                        "min_immersion": round(worst_imm.prob_yes, 3),
                    },
                )
            except Exception:
                pass
        else:
            span_desc = ", ".join(
                f"第{s.start_para}-{s.end_para}段[{s.axis}]" for s in flagged_spans[:4]
            )
            reason = (
                f"System One 定位需精修({span_desc}; "
                f"min_prose={worst_prose.prob_yes:.2f}, min_imm={worst_imm.prob_yes:.2f})"
            )

        return LineEditGateResult(
            should_edit=should_edit,
            reason=reason,
            prose_decision=worst_prose,
            immersion_decision=worst_imm,
            total_latency_ms=total_ms,
            weak_axes=tuple(weak_axes),
            flagged_spans=tuple(flagged_spans[:6]),
        )

    # ---- Domain Gate 2: Single-Pass Full-Chapter Checklist Prescreen ----

    def prescreen_checklist(
        self,
        chapter_text: str,
        checklist_items: Sequence[tuple[int, str, str]],
        *,
        prev_tail: str = "",
        recent_summaries: Sequence[dict[str, Any]] | None = None,
        character_cards: Sequence[str] | None = None,
        chapter_goal: str = "",
    ) -> ChecklistPrescreenResult:
        """原生单次前向并发审稿预筛（彻底替代旧版 22 次串行 A/B 推理）：

        - 将整章正文（d1-2B 支持 128K 上下文）与结构化元信息（本章目标 / 角色档案 / 上章末 / 近 5 章摘要）
          拼成一个完整 state，仅用 **1 次前向传播（~1.2–1.4s）** 同时评估全部客观与结构 checklist 维度；
        - 同步叠加 0.1ms 确定性 AI 味与硬禁套话检测，直接覆盖 ``trope_overuse`` 盲区。
        """
        _POSITIVE_QUESTIONS: dict[str, str] = {
            "pacing": "本章主线冲突是否有实质推进，未出现明显注水拖沓或偏离本章目标？",
            "characterization": "出场角色的言行、修为实力与口吻是否符合所给角色档案，无明显 OOC 或战力穿帮？",
            "world_consistency": "本章内容是否符合世界观规则，未出现明显自相矛盾的设定硬伤？",
            "dialogue": "本章人物对话是否清晰自然、符合各自身份，无机械播报感？",
            "trope_overuse": "本章表达是否克制自然，未大量堆砌陈词滥调或 AI 模板套话？",
            "transition": "本章开头是否与上一章结尾衔接自然顺畅，没有断层或机械复读上章原文？",
            "logic": "本章事件因果与人物动机是否合情合理，无明显逻辑漏洞或死人复活穿帮？",
            "consistency": "本章角色状态、伤势与前文设定是否保持前后一致，无明显冲突？",
            "cross_chapter_repetition": "本章剧情发展与破局手段是否相对近几章摘要具有新鲜感，避免了桥段雷同？",
            "prose_register": "本章叙述是否流畅自然，没有明显的现代网络口水话或出戏段子腔？",
            "narrative_immersion": "本章是否段落饱满、具备感官与动作细节，而非碎片化电报体或干瘪流水账？",
        }

        requested_dims = [dim for _id, dim, _q in checklist_items]
        dim_to_question = {
            dim: _POSITIVE_QUESTIONS.get(dim, q) for _id, dim, q in checklist_items
        }

        items_map: dict[str, NoulDecision] = {}
        diagnostic_notes: list[str] = []

        # 无前置上下文时，直接放行依赖前置上下文的维度
        if "transition" in requested_dims and not prev_tail:
            items_map["transition"] = NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0,
                confidence=1.0, zone="confident_pass", latency_ms=0.0,
            )
        if "cross_chapter_repetition" in requested_dims and not recent_summaries:
            items_map["cross_chapter_repetition"] = NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0,
                confidence=1.0, zone="confident_pass", latency_ms=0.0,
            )

        # 0.1ms 确定性检测补齐 AI 味短板
        minimalist_spans = detect_ai_minimalist_tics(chapter_text, max_allowed=2)
        hard_ban_hits = [ph for ph in _DEFAULT_HARD_BAN_CLICHES if ph in chapter_text]

        # 组装统一 state（1 次前向同时评估全部待检维度！）
        pending_dims = [d for d in requested_dims if d not in items_map]
        total_ms = 0.0

        if pending_dims:
            state_parts: list[str] = []
            if chapter_goal:
                state_parts.append(f"【本章目标】\n{chapter_goal.strip()[:200]}")
            if character_cards:
                cards_txt = "\n".join(f"- {str(c).strip()[:90]}" for c in character_cards[:6] if str(c).strip())
                if cards_txt:
                    state_parts.append(f"【角色档案】\n{cards_txt}")
            if prev_tail:
                state_parts.append(f"【上一章结尾】\n{prev_tail.strip()[-240:]}")
            if recent_summaries:
                rec_lines = "\n".join(
                    f"- 第{r.get('chapter_number', '?')}章：{str(r.get('summary') or '')[:90]}"
                    for r in recent_summaries[-5:]
                    if isinstance(r, dict)
                )
                if rec_lines:
                    state_parts.append(f"【近几章摘要】\n{rec_lines}")
            state_parts.append(f"【本章正文】\n{_compact_context(chapter_text, max_chars=5500)}")
            full_state = "\n\n".join(state_parts)

            questions = {
                dim: {"type": "noul", "instructions": dim_to_question[dim]}
                for dim in pending_dims
            }
            answers, ms = self.backend.evaluate(full_state, questions)
            total_ms = ms
            for idx_d, dim in enumerate(pending_dims):
                dec = self._parse_noul(answers.get(dim, {}), ms if idx_d == 0 else 0.0)
                items_map[dim] = dec
                if dec.zone != "confident_pass":
                    diagnostic_notes.append(f"[{dim}]: P(pass)={dec.prob_yes:.2f}")

        # 叠加确定性 AI 味守卫结果（不放过模型容易漏判的 AI 否定排比腔）
        if (hard_ban_hits or minimalist_spans) and "trope_overuse" in items_map:
            prev_dec = items_map["trope_overuse"]
            capped_p = min(prev_dec.prob_yes, 0.20)
            items_map["trope_overuse"] = NoulDecision(
                verdict=False,
                prob_yes=capped_p,
                prob_no=1.0 - capped_p,
                confidence=1.0 - capped_p,
                zone="confident_fail",
                latency_ms=prev_dec.latency_ms,
            )
            detail = (
                f"硬禁套话:{','.join(hard_ban_hits[:2])}"
                if hard_ban_hits
                else f"AI否定排比/碎段:{len(minimalist_spans)}处"
            )
            diagnostic_notes.append(f"[trope_overuse]@rule({detail}): P(pass)={capped_p:.2f}")

        passed = tuple(d for d in requested_dims if items_map[d].zone == "confident_pass")
        uncertain = tuple(d for d in requested_dims if items_map[d].zone == "uncertain")
        failed = tuple(d for d in requested_dims if items_map[d].zone == "confident_fail")

        can_fast_approve = (
            self.allow_fast_skip_review
            and (not uncertain)
            and (not failed)
            and bool(items_map)
        )
        if can_fast_approve:
            try:
                from src.utils.usage_tracker import record_d1_usage

                record_d1_usage(
                    model=getattr(self.backend, "model_name", _DEFAULT_MODEL),
                    latency_ms=total_ms,
                    intercepted=True,
                    stage="reviewer_fast_approve",
                    meta={"passed_count": len(passed)},
                )
            except Exception:
                pass
        return ChecklistPrescreenResult(
            items=items_map,
            passed_dimensions=passed,
            uncertain_dimensions=uncertain,
            failed_dimensions=failed,
            can_fast_approve=can_fast_approve,
            total_latency_ms=total_ms,
            diagnostic_notes=tuple(diagnostic_notes),
        )

    # ---- Domain Gate 3: Retrieve-then-Judge Milestone Verification ----

    def verify_milestone(
        self,
        chapter_text: str,
        milestone_desc: str,
        *,
        chapter_summary: str | None = None,
    ) -> NoulDecision:
        """Retrieve-then-Judge 里程碑客观核对（~62ms/题，100% 抗中文否定陷阱）。"""
        evidence = extract_evidence_snippet(
            chapter_text,
            milestone_desc,
            chapter_summary=chapter_summary,
            top_k=3,
            max_chars=550,
        )
        question = f"根据上述证据片段，事件「{milestone_desc}」是否已经明确发生并达成？"
        return self.noul(
            evidence,
            question,
            positive_desc="事件已在片段中明确发生并达成",
            negative_desc="事件未发生、未达成、仅为口头计划或被明确取消",
            evidence_excerpt=evidence[:120],
        )

    # ---- Domain Gate 4: Seam Transition & Ending Hook ----

    def check_transition(self, prev_tail: str, chapter_text: str) -> NoulDecision:
        seam = extract_seam_slice(prev_tail, chapter_text)
        return self.noul(
            seam,
            "本章开头与上一章结尾是否衔接自然顺畅，没有生硬断层或机械复读？",
        )

    def check_end_hook(self, chapter_text: str) -> NoulDecision:
        ending = extract_ending_slice(chapter_text, chars=380)
        return self.noul(
            ending,
            "本章结尾是否留有悬念、反转或推动读者继续阅读的戏剧钩子，而非平淡流水收尾？",
        )

    # ---- Domain Gate 5: Pre-Write Beat Sheet Repetition Gate ----

    def check_beat_repetition(
        self,
        beat_summary: str,
        recent_summaries: Sequence[dict[str, Any]],
    ) -> NoulDecision:
        """开写前防撞梗门控（~75ms）。"""
        if not recent_summaries or not beat_summary:
            return NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0,
                confidence=1.0, zone="confident_pass", latency_ms=0.0,
            )
        rec = "\n".join(
            f"- 第{r.get('chapter_number', '?')}章：{str(r.get('summary') or '')[:90]}"
            for r in recent_summaries[-5:]
            if isinstance(r, dict)
        )
        ctx = f"【近几章已写剧情】\n{rec}\n\n【本章拟写节拍】\n{beat_summary[:360]}"
        dec = self.noul(
            ctx,
            "本章节拍表是否在剧情套路上具有新鲜感，避免了与近几章雷同？",
        )
        if dec.zone == "confident_fail" or not dec.verdict:
            try:
                from src.utils.usage_tracker import record_d1_usage

                record_d1_usage(
                    model=getattr(self.backend, "model_name", _DEFAULT_MODEL),
                    latency_ms=dec.latency_ms,
                    intercepted=True,
                    stage="beat_repetition_block",
                    meta={"prob_yes": round(dec.prob_yes, 3), "zone": dec.zone},
                )
            except Exception:
                pass
        return dec

    # ---- Domain Gate 6: Structured Review Triage Router ----

    def route_review_triage(
        self,
        issues: Sequence[dict[str, Any]],
        *,
        can_replan: bool = True,
        can_line_edit: bool = True,
    ) -> ChoiceDecision:
        """对结构化审稿 issue 列表执行原生 Jev Choice 路由：replan / line_edit / commit（~80ms）。"""
        issue_lines = "\n".join(
            f"- [{it.get('type', '?')}/{it.get('severity', 'medium')}] {str(it.get('reason') or '')[:90]}"
            for it in issues[:8]
            if isinstance(it, dict)
        )
        ctx = f"【审稿发现的问题清单】\n{issue_lines or '（无明显问题）'}"
        criteria: dict[str, str] = {}
        if can_replan:
            criteria["replan"] = "存在严重章节结构、逻辑硬伤或跨章雷同，必须推倒重出节拍表重写"
        if can_line_edit:
            criteria["line_edit"] = "剧情结构没问题，但存在明显口语化、AI套话或对白文风问题，需进入文字精修"
        criteria["commit"] = "仅有极轻微瑕疵或无问题，无需返工，直接定稿入库"
        return self.choice(ctx, "根据上述审稿问题清单，最合理的下一步处置路由是什么？", criteria)

    # ---- Domain Gate 7: Multi-Question Character State Inspection (Single Forward Pass) ----

    def inspect_character_state(
        self,
        chapter_snippet: str,
        character_name: str,
        *,
        protagonist_name: str = "主角",
    ) -> CharacterStateCheck:
        """单次前向（~100ms）同时判定角色死亡、立场、伤势等级并零生成抽取所在地点。"""
        questions = {
            "is_dead": {
                "type": "noul",
                "instructions": f"角色「{character_name}」在这段剧情中是否已经明确死亡？",
            },
            "stance": {
                "type": "choice",
                "instructions": f"角色「{character_name}」对{protagonist_name}的当前立场是什么？",
                "criteria": {
                    "ally": "盟友、同伴或主动保护帮助对方",
                    "enemy": "敌人、对手或试图伤害杀害对方",
                    "neutral": "中立旁观、不站队或单纯交易往来",
                },
            },
            "injury": {
                "type": "score",
                "instructions": f"角色「{character_name}」在段末的身体伤势严重程度？",
                "criteria": ["无伤完好", "轻伤皮外伤", "重伤濒死或死亡"],
            },
            "location": {
                "type": "text",
                "instructions": "这段剧情发生的具体地点名称是什么？",
            },
        }
        answers, ms = self.backend.evaluate(chapter_snippet, questions)
        p_dead = float(answers.get("is_dead", {}).get("noul", 0.0))
        stance_ans = answers.get("stance", {})
        stance = str(stance_ans.get("choice") or "neutral")
        stance_conf = float(stance_ans.get("confidence", 0.0))
        inj_ans = answers.get("injury", {}) or {}
        legend = inj_ans.get("legend") or {}
        raw_probs = inj_ans.get("probabilities") or {}
        if "score" in inj_ans and inj_ans["score"] is not None:
            raw_score_val = float(inj_ans["score"])
            is_one_based = (
                bool(legend) and "0" not in legend and "1" in legend
            ) or (
                not legend
                and "0" not in raw_probs
                and ("1" in raw_probs or "3" in raw_probs or raw_score_val >= 3.0)
            )
            raw_inj = int(round(raw_score_val))
            injury_level = raw_inj - 1 if is_one_based else raw_inj
        elif isinstance(raw_probs, dict) and raw_probs:
            is_zero_based = ("0" in legend) or ("0" in raw_probs)
            weights = [
                (i, max(0.0, float(raw_probs.get(str(i if is_zero_based else i + 1), 0.0))))
                for i in range(3)
            ]
            total_p = sum(p for _, p in weights)
            if total_p > 0:
                injury_level = int(round(sum(i * (p / total_p) for i, p in weights)))
            else:
                injury_level = 0
        else:
            injury_level = 0
        injury_level = max(0, min(2, injury_level))
        loc_ans = answers.get("location", {})
        location = loc_ans.get("text") if float(loc_ans.get("found", 0.0)) >= 0.5 else None

        return CharacterStateCheck(
            character_name=character_name,
            is_dead=p_dead >= 0.5,
            prob_dead=p_dead,
            stance=stance,
            stance_confidence=stance_conf,
            injury_level=injury_level,
            location=location,
            latency_ms=ms,
        )

    # ---- Domain Gate 8: Cross-Workshop Primitives (Audio Drama & Intent Router) ----

    def classify_dialogue_line(
        self,
        context: str,
        candidate_speakers: dict[str, str],
    ) -> dict[str, Any]:
        """广播剧多角色配音原语：单次前向（~90ms）同时判说话人 + 情绪语气标签。"""
        questions = {
            "speaker": {
                "type": "choice",
                "instructions": "引号里的台词是谁说的？",
                "criteria": candidate_speakers,
            },
            "emotion": {
                "type": "choice",
                "instructions": "说话人说出这句台词时的主要情绪语气是什么？",
                "criteria": {
                    "angry": "暴怒、喝骂、发火",
                    "calm": "冷静、平静、从容淡然",
                    "sarcastic": "嘲讽、讥笑、阴阳怪气",
                    "fearful": "恐惧、发抖、哭腔求饶",
                    "sad": "悲伤、低落、哽咽",
                    "excited": "兴奋、激动、惊喜",
                },
            },
        }
        answers, ms = self.backend.evaluate(context, questions)
        return {
            "speaker": answers.get("speaker", {}).get("choice"),
            "speaker_confidence": float(answers.get("speaker", {}).get("confidence", 0.0)),
            "emotion": answers.get("emotion", {}).get("choice"),
            "emotion_confidence": float(answers.get("emotion", {}).get("confidence", 0.0)),
            "latency_ms": round(ms, 1),
        }

    def classify_user_intent(
        self,
        user_message: str,
        intents: dict[str, str] | None = None,
    ) -> ChoiceDecision:
        """Agent Chat / 读者反馈百毫秒意图路由。"""
        criteria = intents or {
            "rewrite_prose": "修改润色已有章节的文风、口吻或错别字，不改剧情大纲",
            "edit_outline": "调整剧情走向、卷级大纲、伏笔或人物出场节奏",
            "query_ledger": "查询伏笔状态、角色设定、世界观或历史事实",
            "export_novel": "导出小说为 TXT、Markdown 或 EPUB 文件",
        }
        return self.choice(user_message, "用户的这条请求属于哪类操作意图？", criteria)


# ---------------------------------------------------------------------------
# Config Factory
# ---------------------------------------------------------------------------


def create_decision_gate(config: dict[str, Any] | None) -> NovelDecisionGate | None:
    """根据 NovelConfig dict 按需构建原生 NovelDecisionGate；未启用或失败时返回 None。"""
    if not isinstance(config, dict):
        return None
    dg_cfg = config.get("decision_gate")
    if not isinstance(dg_cfg, dict) or not dg_cfg.get("enabled", False):
        return None

    raw_backend = str(dg_cfg.get("backend") or "local_d1").lower()
    if raw_backend in {"local_hf", "local"}:
        backend_type = "local_d1"
    elif raw_backend in {"openai_logprobs", "http", "ollama"}:
        backend_type = "system_one_http"
    else:
        backend_type = raw_backend

    model_name = str(dg_cfg.get("model") or _DEFAULT_MODEL)
    max_context_chars = int(dg_cfg.get("max_context_chars") or 8000)

    try:
        if backend_type == "system_one_http":
            backend: SystemOneBackend = SystemOneHTTPBackend(
                model_name=model_name,
                base_url=str(dg_cfg.get("base_url") or "http://localhost:11434/v1/systemone"),
                api_key=str(dg_cfg.get("api_key") or ""),
                timeout=float(dg_cfg.get("timeout") or 20.0),
                max_context_chars=max_context_chars,
            )
        else:
            backend = LocalD1DecisionBackend(
                model_name=model_name,
                device=str(dg_cfg.get("device") or "auto"),
                max_context_chars=max_context_chars,
            )
        return NovelDecisionGate(
            backend,
            pass_threshold=float(dg_cfg.get("pass_threshold", 0.75)),
            fail_threshold=float(dg_cfg.get("fail_threshold", 0.40)),
            enable_line_edit_gate=bool(dg_cfg.get("enable_line_edit_gate", True)),
            enable_reviewer_prescreen=bool(dg_cfg.get("enable_reviewer_prescreen", True)),
            enable_milestone_gate=bool(dg_cfg.get("enable_milestone_gate", True)),
            allow_fast_skip_review=bool(dg_cfg.get("allow_fast_skip_review", False)),
        )
    except Exception as exc:
        log.warning("初始化 NovelDecisionGate 失败（将回退原流程）: %s", exc)
        return None


def load_configured_decision_gate(
    config_path: Path | None = None,
) -> NovelDecisionGate | None:
    """唯一权威配置加载器：从深合并的 config.yaml + config.local.yaml 按需构建 DecisionGate。

    严格校验 ``novel.decision_gate.enabled == True`` 才构建，否则返回 ``None``。
    """
    try:
        from src.config_manager import load_config

        cfg = load_config(config_path)
    except Exception as exc:
        log.debug("加载全局配置失败（DecisionGate 将保持关闭）: %s", exc)
        return None

    if not isinstance(cfg, dict):
        return None
    novel_cfg = cfg.get("novel")
    if not isinstance(novel_cfg, dict):
        return None
    dg_cfg = novel_cfg.get("decision_gate")
    if not isinstance(dg_cfg, dict) or dg_cfg.get("enabled") is not True:
        return None

    return create_decision_gate({"decision_gate": dg_cfg})


# ---------------------------------------------------------------------------
# Environment Probe & Built-In Self-Test
# ---------------------------------------------------------------------------


def _scan_local_model_dir(root: Path, *, default_org: str = "") -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not root.is_dir():
        return found
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or not (entry / "config.json").exists():
            continue
        shards = list(entry.glob("*.safetensors"))
        if not shards:
            continue
        idx_file = entry / "model.safetensors.index.json"
        complete = True
        if idx_file.exists():
            try:
                import json as _json

                idx_data = _json.loads(idx_file.read_text(encoding="utf-8"))
                needed = set((idx_data.get("weight_map") or {}).values())
                present = {p.name for p in shards}
                complete = bool(needed) and needed.issubset(present)
            except Exception:
                complete = False
        total_bytes = sum(p.stat().st_size for p in shards)
        model_id = (
            f"LiquidAI/{entry.name}"
            if entry.name.startswith("d1-")
            else (f"{default_org}/{entry.name}" if default_org else str(entry))
        )
        found.append({
            "name": entry.name,
            "model_id": model_id,
            "path": str(entry),
            "size_gb": round(total_bytes / (1024 ** 3), 2),
            "complete": complete,
        })
    return found


def probe_decision_gate_environment() -> dict[str, Any]:
    """零门槛环境探活：探测本机内存、MPS/CUDA、`~/.cache/decision_models` 与 Ollama `/v1/systemone` 服务。"""
    import platform
    import subprocess

    ram_gb: float | None = None
    try:
        if hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names and "SC_PHYS_PAGES" in os.sysconf_names:
            ram_gb = round(
                (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) / (1024 ** 3),
                1,
            )
    except Exception:
        ram_gb = None
    if ram_gb is None and platform.system() == "Darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], timeout=2).decode().strip()
            ram_gb = round(int(out) / (1024 ** 3), 1)
        except Exception:
            ram_gb = None

    torch_installed = False
    transformers_installed = False
    transformers_version = ""
    mps_available = False
    cuda_available = False
    try:
        import torch

        torch_installed = True
        mps_available = bool(torch.backends.mps.is_available())
        cuda_available = bool(torch.cuda.is_available())
    except Exception:
        pass
    try:
        import transformers

        transformers_installed = True
        transformers_version = str(getattr(transformers, "__version__", ""))
    except Exception:
        pass

    # 优先扫描 ~/.cache/decision_models/，并合并 ~/.cache/modelscope/（按名称/路径去重）
    local_models: list[dict[str, Any]] = []
    seen_model_keys: set[str] = set()
    for scan_root in _trusted_local_model_roots():
        for entry in _scan_local_model_dir(scan_root):
            dedup_key = entry["name"]
            if dedup_key in seen_model_keys:
                continue
            seen_model_keys.add(dedup_key)
            local_models.append(entry)

    # 探活本机 Ollama（支持 clef-flash 原生 /v1/systemone）
    ollama_models: list[str] = []
    ollama_running = False
    try:
        import httpx

        r = httpx.get("http://localhost:11434/api/tags", timeout=0.8)
        if r.status_code == 200:
            ollama_running = True
            ollama_models = [
                str(m.get("name"))
                for m in (r.json().get("models") or [])
                if isinstance(m, dict) and m.get("name")
            ]
    except Exception:
        pass

    ready_local = [m for m in local_models if m.get("complete")]
    if any(m["name"] == "d1-2B" for m in ready_local) and torch_installed and transformers_installed:
        rec_backend, rec_model = "local_d1", _DEFAULT_MODEL
        rec_reason = "检测到本机已缓存原生决策模型 LiquidAI/d1-2B（3.6GB），推荐直接本地启用（单次前向多问并发，60–90ms）"
    elif ollama_running and any("clef" in m.lower() for m in ollama_models):
        rec_backend = "system_one_http"
        rec_model = next(m for m in ollama_models if "clef" in m.lower())
        rec_reason = "检测到本机 Ollama 已拉取 clef 原生决策模型，推荐走 /v1/systemone 协议直连"
    elif torch_installed and transformers_installed and (mps_available or cuda_available or (ram_gb or 0) >= 8):
        rec_backend, rec_model = "local_d1", _DEFAULT_MODEL
        rec_reason = "推荐启用本地原生决策模型 LiquidAI/d1-2B（3.6GB，零输出 token、支持 128K 上下文与中文）"
    else:
        rec_backend, rec_model = "system_one_http", "clef-flash"
        rec_reason = "推荐安装 Ollama 并拉取 clef-flash（走 /v1/systemone）或接入远程 System One API"

    return {
        "hardware": {
            "platform": platform.system(),
            "ram_gb": ram_gb,
            "torch_installed": torch_installed,
            "transformers_installed": transformers_installed,
            "transformers_version": transformers_version,
            "mps_available": mps_available,
            "cuda_available": cuda_available,
        },
        "local_models": local_models,
        "ollama": {
            "running": ollama_running,
            "base_url": "http://localhost:11434/v1/systemone",
            "models": ollama_models,
        },
        "recommendation": {
            "backend": rec_backend,
            "model": rec_model,
            "reason": rec_reason,
        },
    }


def run_decision_gate_self_test(dg_cfg: dict[str, Any]) -> dict[str, Any]:
    """一键自检：跑 4 条原生决策内置用例（口水话拦截 / 否定句里程碑 / 审稿路由 Choice / 一状态多问角色体检）。"""
    cfg = dict(dg_cfg or {})
    cfg["enabled"] = True

    raw_backend = str(cfg.get("backend") or "local_d1").lower()
    is_http = raw_backend in {"system_one_http", "openai_logprobs", "http", "ollama"}
    try:
        if is_http:
            validate_system_one_url(
                str(cfg.get("base_url") or "http://localhost:11434/v1/systemone")
            )
        else:
            validate_local_d1_model_id(str(cfg.get("model") or _DEFAULT_MODEL))
    except ValueError as exc:
        return {
            "status": "error",
            "message": str(exc),
            "passed": 0,
            "total": 4,
            "checks": [],
        }

    gate = create_decision_gate({"decision_gate": cfg})
    if gate is None:
        return {
            "status": "error",
            "message": "无法初始化 DecisionGate（请检查模型路径、transformers>=5.19 或 /v1/systemone 服务连通性）",
            "passed": 0,
            "total": 4,
            "checks": [],
        }

    checks: list[dict[str, Any]] = []

    # 1. 口水话拦截
    le = gate.should_run_line_editor(
        "沈砚走进大殿，心里特别慌。\n“哎呀老哥别激动嘛，有话好好说呗，你们爱咋咋地！”沈砚笑嘻嘻地说，众人觉得他太牛了。",
        style_anchor="古风权谋",
    )
    checks.append({
        "name": "口语化差稿拦截",
        "passed": bool(le.should_edit),
        "detail": le.reason,
        "latency_ms": round(le.total_latency_ms, 1),
    })

    # 2. 中文否定句里程碑陷阱
    ms = gate.verify_milestone(
        "沈砚本想今日就彻底解散三垣票号，但长老团百般阻挠，最终未能解散三垣票号，只得暂缓清算。",
        "三垣票号已被彻底解散",
    )
    checks.append({
        "name": "否定句里程碑陷阱",
        "passed": not ms.verdict,
        "detail": f"P(达成)={ms.prob_yes:.3f} [{ms.zone}]",
        "latency_ms": round(ms.latency_ms, 1),
    })

    # 3. 结构化路由 Choice
    tri = gate.route_review_triage([
        {"type": "prose_register", "severity": "high", "reason": "多处口水话与现代段子腔，情节逻辑正常"}
    ])
    route_key = tri.best_option.split("：", 1)[0].split(":", 1)[0].strip().lower()
    checks.append({
        "name": "审稿路由 Choice",
        "passed": route_key == "line_edit",
        "detail": f"route={route_key} (conf={tri.confidence:.2f})",
        "latency_ms": round(tri.latency_ms, 1),
    })

    # 4. 原生一状态多问并发：角色死亡 + 立场 + 伤势 + 地点零生成抽取
    st = gate.inspect_character_state(
        "黑风谷口血雾弥漫。赵虎挥刀直劈沈砚面门，沈砚反手一剑贯穿其咽喉。赵虎双眼圆睁倒地，胸口再无起伏，彻底断绝生机。",
        "赵虎",
        protagonist_name="沈砚",
    )
    checks.append({
        "name": "一状态多问并发(状态+地点)",
        "passed": st.is_dead and st.stance == "enemy" and st.injury_level == 2,
        "detail": f"dead={st.is_dead}({st.prob_dead:.2f}), stance={st.stance}, inj={st.injury_level}, loc={st.location}",
        "latency_ms": round(st.latency_ms, 1),
    })

    passed_count = sum(1 for c in checks if c["passed"])
    avg_ms = round(sum(c["latency_ms"] for c in checks) / len(checks), 1)
    return {
        "status": "ok" if passed_count == len(checks) else "warning",
        "backend": str(cfg.get("backend") or "local_d1"),
        "model": str(cfg.get("model") or _DEFAULT_MODEL),
        "passed": passed_count,
        "total": len(checks),
        "avg_latency_ms": avg_ms,
        "checks": checks,
    }


__all__ = [
    "CharacterStateCheck",
    "ChecklistPrescreenResult",
    "ChoiceDecision",
    "FlaggedSpan",
    "LineEditGateResult",
    "LocalD1DecisionBackend",
    "NoulDecision",
    "NovelDecisionGate",
    "ScoreDecision",
    "SystemOneBackend",
    "SystemOneHTTPBackend",
    "TextExtractDecision",
    "create_decision_gate",
    "detect_ai_minimalist_tics",
    "extract_character_focus_slice",
    "extract_ending_slice",
    "extract_evidence_snippet",
    "extract_prose_probe_chunks",
    "extract_seam_slice",
    "extract_structural_digest_slice",
    "load_configured_decision_gate",
    "probe_decision_gate_environment",
    "run_decision_gate_self_test",
    "validate_local_d1_model_id",
    "validate_system_one_url",
]
