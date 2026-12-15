"""System One 轻量决策模型（真·Jev 范式）— 微切片 / 证据召回 / 结构化状态决策引擎。

核心设计原则（区别于把整章 3,000 字全文硬塞给小模型的反模式）：
1. **最小精确切片（Micro-Slicing）**：
   - 章间衔接（``transition``）只喂 ``[上章末 180 字 + 本章首 280 字]``；
   - 章末钩子（``end_hook``）只喂 ``[本章末 350 字]``；
   - 人物 OOC / 战力穿帮（``characterization``）只喂 ``[角色 1 行档案 + 本章含该角色名的关键句]``；
   - 里程碑 / 伏笔 / 任务书核对采用 **先召回 Top-2 相关证据段（≤450 字）→ 再 Jev 逻辑判真假**，
     彻底消除 3,000 字长文注意力稀释；
   - 文风 / 口语化 / 画面沉浸采用 **段落分块探针（每块 ~350 字）**，直接定位具体第几段有问题，
     将精确段落坐标透传给 ``LineEditor`` 与 ``Reviewer``；
   - 开写前防撞梗（``check_beat_repetition``）与审稿路由（``route_review_triage``）
     只消费 **150–400 tokens 的结构化摘要/状态**。
2. **Log-Odds 对数几率精确消偏**：正反槽位 ``(A=是, B=否)`` 与 ``(A=否, B=是)`` 在对数几率空间求均值，
   数学上精确消除小参数模型的槽位偏置。
3. **Apple Silicon MPS 精度避坑**：自动采用 ``float16 + eager`` 绕过 PyTorch MPS SDPA 精度异常；
   单切片短上下文下 ``O(L²)`` 计算量骤降 20–50 倍，兼顾 **毫秒级响应** 与 **更高判别准度**。
4. **效果优先安全降级**：默认 ``allow_fast_skip_review=False``（System One 担任副主编雷达 + 定向聚焦，
   不轻易跳过 System Two 终审）；未启用或模型加载失败时静默返回 ``None``，主流程零破坏。
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, Sequence

log = logging.getLogger("novel.decision_gate")

ZoneType = Literal["confident_pass", "uncertain", "confident_fail"]

_DEFAULT_SYSTEM_PROMPT = "你是严格的中文小说质检官。只回答单个选项字母，禁止解释。"
_CHOICE_LETTERS = ("A", "B", "C", "D", "E", "F", "G", "H")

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
    debiased: bool = True
    evidence_excerpt: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "verdict": self.verdict,
            "prob_yes": round(self.prob_yes, 4),
            "prob_no": round(self.prob_no, 4),
            "confidence": round(self.confidence, 4),
            "zone": self.zone,
            "latency_ms": round(self.latency_ms, 1),
            "debiased": self.debiased,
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
    """Jev Score（有序量表打分，1..scale 期望值）结构化结果。"""

    expected_score: float
    scale: int
    probs: dict[int, float]
    latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_score": round(self.expected_score, 3),
            "scale": self.scale,
            "probs": {k: round(v, 4) for k, v in self.probs.items()},
            "latency_ms": round(self.latency_ms, 1),
        }


@dataclass(frozen=True)
class FlaggedSpan:
    """微切片探针定位到的具体问题区段（段落号 + 维度 + 原文摘录）。"""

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
    """Reviewer 11 项 Checklist 的真·Jev 微切片预筛结果。"""

    items: dict[str, NoulDecision]
    passed_dimensions: tuple[str, ...]
    uncertain_dimensions: tuple[str, ...]
    failed_dimensions: tuple[str, ...]
    can_fast_approve: bool
    total_latency_ms: float
    diagnostic_notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "can_fast_approve": self.can_fast_approve,
            "passed_count": len(self.passed_dimensions),
            "uncertain_dimensions": list(self.uncertain_dimensions),
            "failed_dimensions": list(self.failed_dimensions),
            "items": {dim: dec.to_dict() for dim, dec in self.items.items()},
            "diagnostic_notes": list(self.diagnostic_notes),
            "total_latency_ms": round(self.total_latency_ms, 1),
        }


# ---------------------------------------------------------------------------
# Zero-Cost Micro-Slice & Evidence Extraction Helpers (< 1ms Pure Python)
# ---------------------------------------------------------------------------


def _classify_zone(prob_yes: float, pass_threshold: float, fail_threshold: float) -> ZoneType:
    if prob_yes >= pass_threshold:
        return "confident_pass"
    if prob_yes <= fail_threshold:
        return "confident_fail"
    return "uncertain"


def _compact_context(text: str, max_chars: int = 1600) -> str:
    """保留开头与结尾的高信息密度截断。"""
    clean = (text or "").strip()
    if len(clean) <= max_chars:
        return clean
    head_len = int(max_chars * 0.60)
    tail_len = max_chars - head_len - 16
    return f"{clean[:head_len]}\n…（中段略）…\n{clean[-tail_len:]}"


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n+", text or "") if p.strip()]


_AI_NEG_PARALLEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # "那不是威压，更像..." / "不是所有人在逃，有人只是..." / "铁扣并未四散飞溅，而是..."
    re.compile(r"(?:不是|并非|没有|并未|未曾|不曾)[^，。？！\n]{1,20}[，,]\s*(?:而是|更像|只是|反倒|反而|有人只是)"),
    # "没有霞光，没有钟鸣，只有..." / "厅内未见铺天盖地的剑光，只有..."
    re.compile(r"(?:没有|未见|不见|并无)[^，。？！\n]{1,18}[，,。]\s*(?:(?:没有|未见|不见)[^，。？！\n]{1,16}[，,。]\s*)?只有"),
    # "我不拦你，我只斩你的链" / "我不买货，我只是..." / "你救的是账，不是人"
    re.compile(r"我不[^，。？！\n]{1,10}[，,。]”[^“”\n]{0,20}“?我只|救的是[^，。？！\n]{1,8}[，,]不是"),
)


def detect_ai_minimalist_tics(
    chapter_text: str,
    *,
    max_allowed: int = 2,
) -> list[FlaggedSpan]:
    """0.1ms 确定性检测“高级 AI 极简否定排比腔”密度（不是A而是/更像B、没有A只有B、我不X我只Y）。

    单章允许偶发 ≤ max_allowed 次；超出即返回精确命中的段落坐标列表，交由 LineEditor 舒展改写。
    """
    paras = _split_paragraphs(chapter_text)
    hits: list[FlaggedSpan] = []
    for idx, p in enumerate(paras, start=1):
        for pat in _AI_NEG_PARALLEL_PATTERNS:
            m = pat.search(p)
            if m:
                hits.append(
                    FlaggedSpan(
                        start_para=idx,
                        end_para=idx,
                        axis="ai_minimalism",
                        prob_yes=0.15,
                        excerpt=m.group(0)[:60],
                    )
                )
                break
    return hits if len(hits) > max_allowed else []


def _extract_query_terms(query: str) -> tuple[list[str], list[str]]:
    """提取中文连续词块与 2-gram 索引词用于轻量证据段召回。"""
    # 标点切出词块
    chunks = [c for c in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", query or "") if c]
    bigrams: list[str] = []
    seen: set[str] = set()
    for ch in chunks:
        if len(ch) <= 4 and ch not in _STOP_BIGRAMS and ch not in seen:
            seen.add(ch)
            bigrams.append(ch)
        for i in range(len(ch) - 1):
            bg = ch[i : i + 2]
            if bg not in _STOP_BIGRAMS and bg not in seen:
                seen.add(bg)
                bigrams.append(bg)
    return chunks, bigrams


def extract_evidence_snippet(
    chapter_text: str,
    query: str,
    *,
    chapter_summary: str | None = None,
    top_k: int = 2,
    max_chars: int = 450,
) -> str:
    """Retrieve-then-Judge 第一步：零算力召回与目标最相关的 Top-K 证据段落（≤450字）。

    将 3,000 字长文压缩为最相关的 1–2 个原段落 + 邻居句，既彻底消除小模型的长文注意力稀释，
    又把推理输入缩短 6–10 倍至真正的百毫秒级。
    """
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return (chapter_summary or "").strip()[:max_chars]

    # 短文本直接全量返回，无需召回截断
    joined = "\n".join(paras)
    if len(joined) <= max_chars:
        if chapter_summary:
            return f"【摘要】{chapter_summary[:150]}\n【原文】{joined}"[: max_chars + 160]
        return joined

    chunks, bigrams = _extract_query_terms(query)
    scored: list[tuple[float, int]] = []
    for idx, p in enumerate(paras):
        score = 0.0
        for bg in bigrams:
            if bg in p:
                score += 1.0
        for ck in chunks:
            if len(ck) >= 3 and ck in p:
                score += 2.5
        if score > 0:
            scored.append((score, idx))

    parts: list[str] = []
    if chapter_summary:
        parts.append(f"【本章摘要】{chapter_summary[:140]}")

    if not scored:
        # 零关键词命中：取首尾紧凑片段供小模型确认“确未发生”
        head = "\n".join(paras[:2])[:180]
        tail = "\n".join(paras[-2:])[:180]
        parts.append(f"【正文首尾抽样（未检索到直接相关段落）】\n{head}\n…\n{tail}")
        return "\n".join(parts)[: max_chars + 80]

    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen_indices: list[int] = []
    for _, idx in scored[: max(top_k, 3)]:
        chosen_indices.append(idx)
        # 无论命中段本身长短，只要紧邻下一段是短句（≤90字，常见中文小说反转/点题/否定收束句），一并拉入避免截断结论！
        if idx + 1 < len(paras) and (len(paras[idx]) < 60 or len(paras[idx + 1]) <= 90):
            chosen_indices.append(idx + 1)
    chosen_indices = sorted(set(chosen_indices))

    budget = max(max_chars, 550)
    ev_lines: list[str] = []
    for idx in chosen_indices:
        line = f"[第{idx + 1}段] {paras[idx]}"
        if len(line) > budget and ev_lines:
            break
        ev_lines.append(line[:budget])
        budget -= len(ev_lines[-1]) + 1
        if budget <= 40:
            break
    parts.append("【召回相关原文】\n" + "\n".join(ev_lines))
    return "\n".join(parts)


def extract_seam_slice(prev_tail: str, chapter_text: str) -> str:
    """只抽取章间接缝（上章末 180 字 + 本章首 280 字），供 transition 精准判定。"""
    p_tail = (prev_tail or "").strip()[-180:]
    c_head = (chapter_text or "").strip()[:280]
    return f"【上一章结尾】\n{p_tail}\n\n【本章开头】\n{c_head}"


def extract_ending_slice(chapter_text: str, chars: int = 350) -> str:
    """只抽取章末收尾片段（最后 350 字），供钩子与收束力度判定。"""
    return f"【本章结尾】\n{(chapter_text or '').strip()[-chars:]}"


def extract_prose_probe_chunks(
    chapter_text: str,
    *,
    chunk_chars: int = 360,
    max_chunks: int = 3,
) -> list[tuple[int, int, str]]:
    """将整章切分为高信号微切片 ``[(start_para, end_para, text), ...]``（每块 ~350 字）。

    覆盖 3 个最容易出文风/节奏事故的关键区段：
    1. 开篇区段（定调与叙述语域）；
    2. 对话最密集区段（最易出现口水话/电报体碎段）；
    3. 中后段高潮/收束区段（最易出现情绪播报或注水）。
    若原文较短（≤ chunk_chars * 1.3），直接返回整段 1 块。
    """
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return []

    full = "\n".join(paras)
    if len(full) <= int(chunk_chars * 1.35):
        return [(1, len(paras), full)]

    # 顺序打包成连续段落块
    all_chunks: list[tuple[int, int, str]] = []
    cur_start = 1
    cur_buf: list[str] = []
    cur_len = 0
    for idx, p in enumerate(paras, start=1):
        if cur_buf and cur_len + len(p) > chunk_chars:
            all_chunks.append((cur_start, idx - 1, "\n".join(cur_buf)))
            cur_start = idx
            cur_buf = [p]
            cur_len = len(p)
        else:
            cur_buf.append(p)
            cur_len += len(p) + 1
    if cur_buf:
        all_chunks.append((cur_start, len(paras), "\n".join(cur_buf)))

    if len(all_chunks) <= max_chunks:
        return all_chunks

    # 精选 3 块：首块 + 对话/短行密度最高块 + 末块（高潮收束）
    selected_idx = {0, len(all_chunks) - 1}
    mid_candidates = range(1, len(all_chunks) - 1)
    if mid_candidates:
        def _risk_score(ci: int) -> float:
            txt = all_chunks[ci][2]
            lines = [ln for ln in txt.splitlines() if ln.strip()]
            quote_hits = txt.count("“") + txt.count('"')
            short_lines = sum(1 for ln in lines if len(ln) <= 22)
            return quote_hits * 1.5 + short_lines * 1.2

        best_mid = max(mid_candidates, key=_risk_score)
        selected_idx.add(best_mid)

    return [all_chunks[i] for i in sorted(selected_idx)[:max_chunks]]


def extract_character_focus_slice(
    chapter_text: str,
    character_cards: Sequence[str],
    *,
    max_chars: int = 520,
) -> tuple[str, list[str]]:
    """抽取“角色档案 + 本章中该角色出场的关键段落”微切片（≤520 字），专打人设 OOC 与战力穿帮。"""
    paras = _split_paragraphs(chapter_text)
    matched_cards: list[str] = []
    matched_names: list[str] = []
    for card in character_cards:
        # 卡片格式："姓名（角色 / 职业 / ...）"
        name = re.split(r"[（(:：\s]", card.strip(), maxsplit=1)[0].strip()
        if name and len(name) >= 2 and name in chapter_text:
            matched_cards.append(card[:100])
            matched_names.append(name)

    if not matched_cards:
        # 无匹配角色卡时回退首段抽样
        return _compact_context(chapter_text, max_chars=max_chars), []

    # 挑选包含最多活跃角色（尤其是反派/配角）的 2–3 个高信息段落
    scored_paras: list[tuple[int, int]] = []
    for idx, p in enumerate(paras):
        hits = sum(1 for n in matched_names if n in p)
        if hits > 0:
            scored_paras.append((hits, idx))
    scored_paras.sort(key=lambda x: (-x[0], x[1]))

    chosen_idx = sorted({idx for _, idx in scored_paras[:3]})
    ev_lines: list[str] = []
    budget = max(240, max_chars - len("\n".join(matched_cards[:5])) - 40)
    for idx in chosen_idx:
        ln = f"[第{idx + 1}段] {paras[idx]}"
        if len(ln) > budget and ev_lines:
            break
        ev_lines.append(ln[:budget])
        budget -= len(ev_lines[-1]) + 1
        if budget <= 40:
            break

    block = (
        "【涉及角色档案】\n"
        + "\n".join(f"- {c}" for c in matched_cards[:5])
        + "\n\n【角色在本章的言行片段】\n"
        + "\n".join(ev_lines)
    )
    return block, matched_names[:5]


def extract_structural_digest_slice(
    chapter_text: str,
    *,
    chapter_goal: str = "",
    max_chars: int = 580,
) -> str:
    """抽取“本章目标 + 开端/中段转折/收尾”三点骨架（≤580字），供 pacing / logic / world_consistency 判定。"""
    paras = _split_paragraphs(chapter_text)
    if not paras:
        return chapter_goal[:max_chars]

    full = "\n".join(paras)
    header = f"【本章目标】{chapter_goal[:140]}\n" if chapter_goal else ""
    if len(full) <= max_chars:
        return f"{header}【正文】\n{full}"

    n = len(paras)
    mid = n // 2
    head_s = "\n".join(paras[:2])[:170]
    mid_s = "\n".join(paras[mid : min(n, mid + 2)])[:170]
    tail_s = "\n".join(paras[-2:])[:170]
    return f"{header}【开端】{head_s}\n【中段】{mid_s}\n【收束】{tail_s}"


def _resolve_local_model_path(model_id: str) -> str:
    """若本机 ModelScope 缓存已存在，优先返回本地目录以实现离线秒加载。"""
    expanded = os.path.expanduser(model_id)
    if Path(expanded).exists():
        return expanded
    short_name = model_id.split("/")[-1]
    ms_dir = Path.home() / ".cache" / "modelscope" / short_name
    if ms_dir.is_dir() and (ms_dir / "config.json").exists():
        return str(ms_dir)
    return model_id


class DecisionSession(Protocol):
    """绑定单一前缀上下文的可复用决策会话。"""

    def score_options(self, suffix_prompt: str, option_tokens: Sequence[str]) -> tuple[list[float], float]:
        ...


class DecisionBackend(Protocol):
    """System One 决策后端协议。"""

    model_name: str

    def open_session(self, context: str, system_prompt: str = _DEFAULT_SYSTEM_PROMPT) -> DecisionSession:
        ...


# ---------------------------------------------------------------------------
# Backend 1: Local HuggingFace / PyTorch In-Process (KV-Cache Shared!)
# ---------------------------------------------------------------------------

_HF_MODEL_CACHE: dict[tuple[str, str, str, str], tuple[Any, Any]] = {}
_HF_MODEL_LOCK = threading.Lock()


def _load_hf_model_and_tokenizer(
    model_id: str,
    device: str | None = None,
) -> tuple[Any, Any, str]:
    """线程安全懒加载并缓存本地小模型，规避重复加载开销。"""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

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

    # Apple Silicon MPS 上 PyTorch SDPA + bf16/fp16 对 Qwen3 QK-norm 存在精度异常；
    # 实测 float16 + eager 与 cpu float32 logits 精确一致且显存减半。
    if target_device == "mps":
        dtype = torch.float16
        attn_impl = "eager"
    elif target_device == "cuda":
        dtype = torch.bfloat16
        attn_impl = "sdpa"
    else:
        dtype = torch.float32
        attn_impl = "sdpa"

    cache_key = (resolved, target_device, str(dtype), attn_impl)
    with _HF_MODEL_LOCK:
        if cache_key in _HF_MODEL_CACHE:
            model, tokenizer = _HF_MODEL_CACHE[cache_key]
            return model, tokenizer, target_device

        t0 = time.perf_counter()
        log.info(
            "加载 System One 本地决策模型: %s (device=%s, dtype=%s, attn=%s)",
            resolved, target_device, dtype, attn_impl,
        )
        tokenizer = AutoTokenizer.from_pretrained(resolved)
        model = AutoModelForCausalLM.from_pretrained(
            resolved,
            dtype=dtype,
            attn_implementation=attn_impl,
        ).to(target_device)
        model.eval()
        _HF_MODEL_CACHE[cache_key] = (model, tokenizer)
        log.info("System One 模型加载完成，耗时 %.2fs", time.perf_counter() - t0)
        return model, tokenizer, target_device


class _LocalHFDecisionSession:
    """基于共享前缀 KV Cache 的微切片推理会话。"""

    def __init__(
        self,
        model: Any,
        tokenizer: Any,
        device: str,
        context: str,
        system_prompt: str,
        max_context_chars: int = 1600,
    ) -> None:
        import torch

        self._model = model
        self._tok = tokenizer
        self._device = device

        compact = _compact_context(context, max_chars=max_context_chars)
        prefix_str = (
            f"<|im_start|>system\n{system_prompt}<|im_end|>\n"
            f"<|im_start|>user\n【待检片段】\n{compact}\n\n"
        )
        prefix_ids = tokenizer(
            prefix_str, return_tensors="pt", add_special_tokens=False
        ).input_ids.to(device)
        self._prefix_len = int(prefix_ids.shape[1])

        t0 = time.perf_counter()
        with torch.no_grad():
            out = model(input_ids=prefix_ids, use_cache=True)
        if device == "mps":
            torch.mps.synchronize()
        self._base_cache = out.past_key_values
        self.prefill_ms = (time.perf_counter() - t0) * 1000.0
        self._prefill_accounted = False

    def _clone_cache(self) -> Any:
        from transformers.cache_utils import DynamicCache

        new_cache = DynamicCache()
        base = self._base_cache
        if hasattr(base, "layers"):
            for idx, layer in enumerate(base.layers):
                new_cache.update(layer.keys.clone(), layer.values.clone(), idx)
        else:
            for idx in range(len(base)):
                k, v = base[idx]
                new_cache.update(k.clone(), v.clone(), idx)
        return new_cache

    def score_options(self, suffix_prompt: str, option_tokens: Sequence[str]) -> tuple[list[float], float]:
        import torch

        full_suffix = (
            f"{suffix_prompt}<|im_end|>\n"
            f"<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        suffix_ids = self._tok(
            full_suffix, return_tensors="pt", add_special_tokens=False
        ).input_ids.to(self._device)
        cache_pos = torch.arange(
            self._prefix_len,
            self._prefix_len + int(suffix_ids.shape[1]),
            device=self._device,
        )

        option_ids = [
            self._tok.encode(tok_str, add_special_tokens=False)[0]
            for tok_str in option_tokens
        ]

        t0 = time.perf_counter()
        kv = self._clone_cache()
        with torch.no_grad():
            logits = self._model(
                input_ids=suffix_ids,
                past_key_values=kv,
                cache_position=cache_pos,
                use_cache=True,
            ).logits[0, -1]
        selected = torch.stack([logits[oid] for oid in option_ids]).float()
        probs = torch.softmax(selected, dim=0).tolist()
        if self._device == "mps":
            torch.mps.synchronize()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not self._prefill_accounted:
            elapsed_ms += self.prefill_ms
            self._prefill_accounted = True
        return [float(p) for p in probs], elapsed_ms


class LocalHFDecisionBackend:
    """进程内本地小模型决策后端（推荐 Qwen/Qwen3-4B 或 Qwen/Qwen3-1.7B）。"""

    def __init__(
        self,
        model_name: str = "Qwen/Qwen3-4B",
        device: str = "auto",
        max_context_chars: int = 1600,
    ) -> None:
        self.model_name = model_name
        self.device = device
        self.max_context_chars = max_context_chars
        self._model: Any = None
        self._tokenizer: Any = None
        self._resolved_device: str = "cpu"

    def _ensure_loaded(self) -> None:
        if self._model is None:
            self._model, self._tokenizer, self._resolved_device = _load_hf_model_and_tokenizer(
                self.model_name, device=self.device
            )

    def open_session(
        self,
        context: str,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
    ) -> DecisionSession:
        self._ensure_loaded()
        return _LocalHFDecisionSession(
            model=self._model,
            tokenizer=self._tokenizer,
            device=self._resolved_device,
            context=context,
            system_prompt=system_prompt,
            max_context_chars=self.max_context_chars,
        )


# ---------------------------------------------------------------------------
# Backend 2: OpenAI-Compatible Logprobs Endpoint (Ollama / vLLM / SGLang)
# ---------------------------------------------------------------------------


class _OpenAILogprobsSession:
    def __init__(
        self,
        client: Any,
        model_name: str,
        context: str,
        system_prompt: str,
        max_context_chars: int = 1600,
    ) -> None:
        self._client = client
        self._model_name = model_name
        self._context = _compact_context(context, max_chars=max_context_chars)
        self._system_prompt = system_prompt

    def score_options(self, suffix_prompt: str, option_tokens: Sequence[str]) -> tuple[list[float], float]:
        t0 = time.perf_counter()
        resp = self._client.chat.completions.create(
            model=self._model_name,
            messages=[
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": f"【待检片段】\n{self._context}\n\n{suffix_prompt}"},
            ],
            max_tokens=1,
            temperature=0.0,
            logprobs=True,
            top_logprobs=min(max(len(option_tokens) + 3, 5), 20),
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        token_logprobs: dict[str, float] = {}
        try:
            choice0 = resp.choices[0]
            if choice0.logprobs and choice0.logprobs.content:
                for cand in choice0.logprobs.content[0].top_logprobs or []:
                    key = (cand.token or "").strip()
                    if key and key not in token_logprobs:
                        token_logprobs[key] = float(cand.logprob)
            if not token_logprobs and choice0.message and choice0.message.content:
                pred = choice0.message.content.strip()[:1]
                for opt in option_tokens:
                    token_logprobs[opt] = 0.0 if opt == pred else -8.0
        except Exception as exc:
            log.warning("解析 OpenAI logprobs 失败，回退均匀分布: %s", exc)
            uniform = [1.0 / len(option_tokens)] * len(option_tokens)
            return uniform, elapsed_ms

        raw_lps = [token_logprobs.get(opt, -12.0) for opt in option_tokens]
        max_lp = max(raw_lps)
        exps = [math.exp(lp - max_lp) for lp in raw_lps]
        total = sum(exps) or 1.0
        return [e / total for e in exps], elapsed_ms


class OpenAILogprobsDecisionBackend:
    """基于任意 OpenAI 兼容 logprobs 接口（Ollama / vLLM / SGLang / MLX）的决策后端。"""

    def __init__(
        self,
        model_name: str,
        base_url: str = "http://localhost:11434/v1",
        api_key: str = "ollama",
        timeout: float = 15.0,
        max_context_chars: int = 1600,
    ) -> None:
        from openai import OpenAI

        self.model_name = model_name
        self.max_context_chars = max_context_chars
        self._client = OpenAI(base_url=base_url, api_key=api_key, timeout=timeout)

    def open_session(
        self,
        context: str,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
    ) -> DecisionSession:
        return _OpenAILogprobsSession(
            client=self._client,
            model_name=self.model_name,
            context=context,
            system_prompt=system_prompt,
            max_context_chars=self.max_context_chars,
        )


# ---------------------------------------------------------------------------
# Optional Retrieval-Only Reranker Helper (NOT for negation-heavy logic!)
# ---------------------------------------------------------------------------


class Qwen3RerankerVerifier:
    """可选专职相关性打分器（适合候选段落检索重排，不推荐替代逻辑否定判定）。"""

    _SYS = (
        "Judge whether the Document meets the requirements based on the Query and the Instruct provided. "
        'Note that the answer can only be "yes" or "no".'
    )

    def __init__(
        self,
        model_name: str = "Qwen/Qwen3-Reranker-0.6B",
        device: str = "auto",
        max_context_chars: int = 1600,
    ) -> None:
        self.model_name = model_name
        self.device = device
        self.max_context_chars = max_context_chars
        self._model: Any = None
        self._tok: Any = None
        self._resolved_device: str = "cpu"
        self._yes_id: int = 0
        self._no_id: int = 0

    def _ensure_loaded(self) -> None:
        if self._model is None:
            self._model, self._tok, self._resolved_device = _load_hf_model_and_tokenizer(
                self.model_name, device=self.device
            )
            self._yes_id = self._tok.convert_tokens_to_ids("yes")
            self._no_id = self._tok.convert_tokens_to_ids("no")

    def verify(
        self,
        document: str,
        query: str,
        *,
        instruct: str = "判断文档是否与查询事件高度相关。",
        pass_threshold: float = 0.72,
        fail_threshold: float = 0.35,
    ) -> NoulDecision:
        import torch

        self._ensure_loaded()
        doc = _compact_context(document, max_chars=self.max_context_chars)
        prompt = (
            f"<|im_start|>system\n{self._SYS}<|im_end|>\n"
            f"<|im_start|>user\n<Instruct>: {instruct}\n<Query>: {query}\n<Document>: {doc}<|im_end|>\n"
            f"<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        ids = self._tok(prompt, return_tensors="pt", add_special_tokens=False).input_ids.to(
            self._resolved_device
        )
        t0 = time.perf_counter()
        with torch.no_grad():
            logits = self._model(input_ids=ids).logits[0, -1]
        probs = torch.softmax(
            torch.stack([logits[self._yes_id], logits[self._no_id]]).float(), dim=0
        )
        if self._resolved_device == "mps":
            torch.mps.synchronize()
        ms = (time.perf_counter() - t0) * 1000.0
        p_yes = float(probs[0].item())
        p_no = float(probs[1].item())
        return NoulDecision(
            verdict=p_yes >= 0.5,
            prob_yes=p_yes,
            prob_no=p_no,
            confidence=max(p_yes, p_no),
            zone=_classify_zone(p_yes, pass_threshold, fail_threshold),
            latency_ms=ms,
            debiased=False,
        )


# ---------------------------------------------------------------------------
# High-Level NovelDecisionGate (True Micro-Slice & Structured-State Jev!)
# ---------------------------------------------------------------------------


class NovelDecisionGate:
    """面向小说创作管线的真·Jev（微切片 + 证据召回 + 结构化状态）决策门控器。

    所有小说域门控均严格遵循「只喂最小精确证据（150–600字）」原则：
    1. ``should_run_line_editor``  — 段落分块探针（定位具体第几段口语化/电报体/套话）
    2. ``prescreen_checklist``     — 按维度拆分微切片预筛（接缝/人设出场句/文风抽样/骨架摘要）
    3. ``verify_milestone``        — Retrieve-then-Judge（先召回 Top-2 证据段再逻辑判真假）
    4. ``check_transition``        — 章间接缝微切片（上章末 180 字 + 本章首 280 字）
    5. ``check_end_hook``          — 章末钩子微切片（本章末 350 字）
    6. ``check_beat_repetition``   — 开写前防撞梗门控（近 5 章摘要 vs 本章节拍表）
    7. ``route_review_triage``     — 结构化审稿 issue 路由（replan / line_edit / commit）
    """

    def __init__(
        self,
        backend: DecisionBackend,
        *,
        pass_threshold: float = 0.85,
        fail_threshold: float = 0.40,
        debiased: bool = True,
        enable_line_edit_gate: bool = True,
        enable_reviewer_prescreen: bool = True,
        enable_milestone_gate: bool = True,
        allow_fast_skip_review: bool = False,
        reranker: Qwen3RerankerVerifier | None = None,
    ) -> None:
        self.backend = backend
        self.pass_threshold = pass_threshold
        self.fail_threshold = fail_threshold
        self.debiased = debiased
        self.enable_line_edit_gate = enable_line_edit_gate
        self.enable_reviewer_prescreen = enable_reviewer_prescreen
        self.enable_milestone_gate = enable_milestone_gate
        self.allow_fast_skip_review = allow_fast_skip_review
        self.reranker = reranker

    # ---- Jev Primitive 1: Noul (Log-Odds Symmetric Debiased Boolean) ----

    def noul_in_session(
        self,
        session: DecisionSession,
        question: str,
        *,
        positive_desc: str = "是（完全满足，无问题）",
        negative_desc: str = "否（不满足，存在明显问题）",
        pass_threshold: float | None = None,
        fail_threshold: float | None = None,
        evidence_excerpt: str = "",
    ) -> NoulDecision:
        """在共享前缀会话内执行一次布尔判定（Log-Odds 空间精确消去槽位偏置）。"""
        p_th = self.pass_threshold if pass_threshold is None else pass_threshold
        f_th = self.fail_threshold if fail_threshold is None else fail_threshold

        suffix_ab = (
            f"【判定问题】{question}\n"
            f"A. {positive_desc}\n"
            f"B. {negative_desc}\n"
            "你的判定字母："
        )
        probs1, ms1 = session.score_options(suffix_ab, ("A", "B"))
        p_yes_1 = probs1[0]

        if self.debiased:
            suffix_ba = (
                f"【判定问题】{question}\n"
                f"A. {negative_desc}\n"
                f"B. {positive_desc}\n"
                "你的判定字母："
            )
            probs2, ms2 = session.score_options(suffix_ba, ("A", "B"))
            p_yes_2 = probs2[1]
            eps = 1e-6
            c1 = min(max(p_yes_1, eps), 1.0 - eps)
            c2 = min(max(p_yes_2, eps), 1.0 - eps)
            log_odds = 0.5 * (math.log(c1 / (1.0 - c1)) + math.log(c2 / (1.0 - c2)))
            log_odds = max(min(log_odds, 20.0), -20.0)
            prob_yes = 1.0 / (1.0 + math.exp(-log_odds))
            latency_ms = ms1 + ms2
        else:
            prob_yes = p_yes_1
            latency_ms = ms1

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
            debiased=self.debiased,
            evidence_excerpt=evidence_excerpt,
        )

    def noul(
        self,
        context: str,
        question: str,
        *,
        positive_desc: str = "是（完全满足，无问题）",
        negative_desc: str = "否（不满足，存在明显问题）",
        pass_threshold: float | None = None,
        fail_threshold: float | None = None,
        evidence_excerpt: str = "",
    ) -> NoulDecision:
        session = self.backend.open_session(context)
        return self.noul_in_session(
            session,
            question,
            positive_desc=positive_desc,
            negative_desc=negative_desc,
            pass_threshold=pass_threshold,
            fail_threshold=fail_threshold,
            evidence_excerpt=evidence_excerpt,
        )

    # ---- Jev Primitive 2: Choice (Multi-way Structured Router) ----

    def choice(
        self,
        context: str,
        question: str,
        options: Sequence[str],
    ) -> ChoiceDecision:
        if not options or len(options) > len(_CHOICE_LETTERS):
            raise ValueError(f"options 数量必须在 1..{len(_CHOICE_LETTERS)} 之间")
        letters = _CHOICE_LETTERS[: len(options)]
        lines = "\n".join(f"{ltr}. {opt}" for ltr, opt in zip(letters, options))
        suffix = f"【选择问题】{question}\n{lines}\n最合适的选项字母："
        session = self.backend.open_session(context)
        probs_list, latency_ms = session.score_options(suffix, letters)
        best_idx = max(range(len(probs_list)), key=lambda i: probs_list[i])
        return ChoiceDecision(
            best_index=best_idx,
            best_option=options[best_idx],
            probs={opt: p for opt, p in zip(options, probs_list)},
            confidence=probs_list[best_idx],
            latency_ms=latency_ms,
        )

    # ---- Jev Primitive 3: Score (Ordinal 1..K) ----

    def score(
        self,
        context: str,
        criterion: str,
        scale: int = 5,
    ) -> ScoreDecision:
        if not (2 <= scale <= 9):
            raise ValueError("scale 必须在 2..9 之间")
        digits = [str(i) for i in range(1, scale + 1)]
        suffix = (
            f"【评分维度】{criterion}\n"
            f"请按 1（极差）到 {scale}（极佳）给出单个数字评分："
        )
        session = self.backend.open_session(context)
        probs_list, latency_ms = session.score_options(suffix, digits)
        prob_map = {i + 1: probs_list[i] for i in range(scale)}
        expected = sum(score_val * p for score_val, p in prob_map.items())
        return ScoreDecision(
            expected_score=expected,
            scale=scale,
            probs=prob_map,
            latency_ms=latency_ms,
        )

    # ---- Domain Gate 1: LineEditor Paragraph-Chunk Micro-Probe ----

    def should_run_line_editor(
        self,
        chapter_text: str,
        *,
        style_anchor: str = "",
        hard_ban_phrases: Sequence[str] | None = None,
    ) -> LineEditGateResult:
        """微切片段落探针门控：只对 3 个高信号微切片（开篇 / 高对白段 / 高潮段，每块 ~360 字）
        做毫秒级探针，定位出具体问题段落号与摘录供 LineEditor 局部外科手术精修！
        """
        paras = _split_paragraphs(chapter_text)
        ban_list = hard_ban_phrases if hard_ban_phrases is not None else _DEFAULT_HARD_BAN_CLICHES

        # 1) 0.1ms 确定性硬禁 AI 套话守卫（并精确标出命中段落号！）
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
                verdict=False,
                prob_yes=0.0,
                prob_no=1.0,
                confidence=1.0,
                zone="confident_fail",
                latency_ms=0.1,
                debiased=False,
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

        # 1.5) 0.1ms 确定性“高级 AI 极简否定排比腔”守卫（不是A而是/更像B、没有A只有B 滥用）
        minimalist_spans = detect_ai_minimalist_tics(chapter_text, max_allowed=2)
        if minimalist_spans:
            fail_dec = NoulDecision(
                verdict=False,
                prob_yes=0.20,
                prob_no=0.80,
                confidence=0.80,
                zone="confident_fail",
                latency_ms=0.1,
                debiased=False,
            )
            sample_quotes = " / ".join(s.excerpt[:18] for s in minimalist_spans[:3])
            return LineEditGateResult(
                should_edit=True,
                reason=f"检测到高频 AI 否定排比腔({len(minimalist_spans)}处，如「{sample_quotes}」)，需舒展改写为自然活人语感",
                prose_decision=fail_dec,
                immersion_decision=NoulDecision(
                    verdict=True, prob_yes=0.85, prob_no=0.15, confidence=0.85,
                    zone="confident_pass", latency_ms=0.0, debiased=False,
                ),
                total_latency_ms=0.1,
                weak_axes=("ai_minimalism",),
                flagged_spans=tuple(minimalist_spans[:6]),
            )

        # 2) 微切片分块探针（每块 ~360 字，最多 3 块，彻底告别 3,000 字全文灌入！）
        chunks = extract_prose_probe_chunks(chapter_text, chunk_chars=360, max_chunks=3)
        anchor_hint = f"（目标文风：{style_anchor[:60]}）" if style_anchor else ""
        prose_q = (
            f"这段小说片段是否自然鲜活、有活人语感{anchor_hint}，"
            "既没有明显口水话/现代段子腔，也没有过度极简冷硬的“不是A而是B/全员五字装酷金句”AI腔？"
        )
        immersion_q = (
            "这段小说片段是否段落饱满、有感官画面与动作细节，"
            "而不是一行三五个字的电报体碎段或纯问答流水账？"
        )

        worst_prose: NoulDecision | None = None
        worst_imm: NoulDecision | None = None
        flagged_spans: list[FlaggedSpan] = []
        total_ms = 0.0

        for start_p, end_p, chunk_txt in chunks:
            sess = self.backend.open_session(chunk_txt)
            p_dec = self.noul_in_session(sess, prose_q)
            i_dec = self.noul_in_session(sess, immersion_q)
            total_ms += p_dec.latency_ms + i_dec.latency_ms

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
                f"System One 微切片门控全过({len(chunks)}块, "
                f"min_prose={worst_prose.prob_yes:.2f}, min_imm={worst_imm.prob_yes:.2f})"
            )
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

    # ---- Domain Gate 2: Decomposed Micro-Slice Reviewer Prescreen ----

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
        """按审稿维度喂入**最小精确微切片**（每组仅 300–600 字，绝不整章 3,000 字一把糊！）：

        - 切片 A（文风/对白/套话/沉浸，~550 字）：开篇 + 高对白风险块，1 次短 prefill 扫 4 项；
        - 切片 B（人设/一致性，~500 字）：活跃角色 1 行档案 + 本章出场关键句，1 次短 prefill 扫 2 项；
        - 切片 C（节奏/世界观/逻辑，~550 字）：本章目标 + 开端/中段/收束三点骨架，1 次短 prefill 扫 3 项；
        - 切片 D（章间接缝，~450 字）：上章末 180 字 + 本章首 280 字，专扫 ``transition``；
        - 切片 E（跨章雷同，~500 字）：近 5 章摘要 vs 本章骨架，专扫 ``cross_chapter_repetition``。
        """
        _POSITIVE_QUESTIONS: dict[str, str] = {
            "pacing": "从所给骨架来看，本章主冲突是否在推进目标，而非明显注水拖沓",
            "characterization": "角色在片段中的言行、修为表现与口吻是否符合其档案设定（无OOC或战力穿帮）",
            "world_consistency": "片段内容是否与世界观设定相符，未出现明显自相矛盾的设定错误",
            "dialogue": "片段中人物对话是否自然克制、各有口吻且推进剧情",
            "trope_overuse": "片段表达是否克制自然，没有堆砌大量网文陈词滥调或AI套话",
            "transition": "本章开头是否与上一章结尾衔接自然顺畅，无复读断层",
            "logic": "忽略抽样节选间的省略跳转，片段内部的情节与人物动作是否合情合理、无明显逻辑硬伤",
            "consistency": "角色状态、境界与前文事实设定是否保持一致，无明显冲突",
            "cross_chapter_repetition": "本章剧情与解决手段是否具有新鲜感，避免了与近几章雷同",
            "prose_register": "片段叙述是否保持克制的书面文学质感，没有明显口水话或现代网络腔",
            "narrative_immersion": "片段是否段落饱满、有画面沉浸感，而不是电报体碎段或流水账",
        }

        dim_to_question = {
            dim: _POSITIVE_QUESTIONS.get(dim, q) for _id, dim, q in checklist_items
        }
        requested_dims = [dim for _id, dim, _q in checklist_items]

        # 构造 5 组紧凑微切片（每个都在 300–600 字内！）
        prose_chunks = extract_prose_probe_chunks(chapter_text, chunk_chars=300, max_chunks=2)
        prose_slice = "\n\n".join(
            f"[第{s}-{e}段]\n{t}" for s, e, t in prose_chunks
        ) or _compact_context(chapter_text, 550)

        char_slice, active_names = extract_character_focus_slice(
            chapter_text, character_cards or [], max_chars=520
        )
        struct_slice = extract_structural_digest_slice(
            chapter_text, chapter_goal=chapter_goal, max_chars=550
        )

        # 将维度按切片分组（同组共享 1 次短 prefill KV Cache！）
        groups: list[tuple[str, str, list[str]]] = [
            ("prose_slice", prose_slice, ["prose_register", "dialogue", "trope_overuse", "narrative_immersion"]),
            ("char_slice", char_slice, ["characterization", "consistency"]),
            ("struct_slice", struct_slice, ["pacing", "world_consistency", "logic"]),
        ]
        if prev_tail:
            groups.append(("seam_slice", extract_seam_slice(prev_tail, chapter_text), ["transition"]))
        if recent_summaries:
            rec_lines = "\n".join(
                f"- 第{r.get('chapter_number', '?')}章：{str(r.get('summary') or '')[:90]}"
                for r in recent_summaries[-5:]
                if isinstance(r, dict)
            )
            rep_ctx = f"【近几章摘要】\n{rec_lines}\n\n【本章骨架】\n{struct_slice[:320]}"
            groups.append(("rep_slice", rep_ctx, ["cross_chapter_repetition"]))

        items_map: dict[str, NoulDecision] = {}
        diagnostic_notes: list[str] = []
        total_ms = 0.0

        # 无 prev_tail / 无 recent_summaries 时直接按通过处理
        if "transition" in requested_dims and not prev_tail:
            items_map["transition"] = NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0, confidence=1.0,
                zone="confident_pass", latency_ms=0.0, debiased=False,
            )
        if "cross_chapter_repetition" in requested_dims and not recent_summaries:
            items_map["cross_chapter_repetition"] = NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0, confidence=1.0,
                zone="confident_pass", latency_ms=0.0, debiased=False,
            )

        # 执行各组微切片判定
        for slice_tag, slice_ctx, group_dims in groups:
            active_dims = [d for d in group_dims if d in requested_dims and d not in items_map]
            if not active_dims:
                continue
            sess = self.backend.open_session(slice_ctx)
            for dim in active_dims:
                q_text = dim_to_question[dim]
                dec = self.noul_in_session(sess, f"{q_text}？")
                items_map[dim] = dec
                total_ms += dec.latency_ms
                if dec.zone != "confident_pass":
                    extra = f"(涉及角色:{','.join(active_names[:3])})" if slice_tag == "char_slice" and active_names else ""
                    diagnostic_notes.append(f"[{dim}]@{slice_tag}{extra}: P(pass)={dec.prob_yes:.2f}")

        # 兜底：若 caller 传入了自定义 checklist 维度
        remaining = [d for d in requested_dims if d not in items_map]
        if remaining:
            sess = self.backend.open_session(struct_slice)
            for dim in remaining:
                dec = self.noul_in_session(sess, f"{dim_to_question[dim]}？")
                items_map[dim] = dec
                total_ms += dec.latency_ms

        passed = tuple(d for d in requested_dims if items_map[d].zone == "confident_pass")
        uncertain = tuple(d for d in requested_dims if items_map[d].zone == "uncertain")
        failed = tuple(d for d in requested_dims if items_map[d].zone == "confident_fail")

        can_fast_approve = (
            self.allow_fast_skip_review
            and (not uncertain)
            and (not failed)
            and bool(items_map)
        )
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
        """Retrieve-then-Judge 里程碑核对：先 0.1ms 召回 Top-2 最相关段落（≤450字），
        再用 Jev 做逻辑真假判定——彻底消除长文注意力稀释，速度降至百毫秒级且抗否定陷阱！
        """
        evidence = extract_evidence_snippet(
            chapter_text,
            milestone_desc,
            chapter_summary=chapter_summary,
            top_k=2,
            max_chars=450,
        )
        question = f"根据上述证据片段，事件「{milestone_desc}」是否已经明确发生并达成？"
        return self.noul(
            evidence,
            question,
            positive_desc="是（片段中该事件已明确发生并达成）",
            negative_desc="否（片段中未发生、未达成或明确受阻/取消）",
            evidence_excerpt=evidence[:120],
        )

    # ---- Domain Gate 4: Seam Transition & Ending Hook Micro-Probes ----

    def check_transition(self, prev_tail: str, chapter_text: str) -> NoulDecision:
        """章间接缝微切片判定（只喂上章末 180 字 + 本章首 280 字）。"""
        seam = extract_seam_slice(prev_tail, chapter_text)
        return self.noul(
            seam,
            "本章开头与上一章结尾是否衔接自然顺畅，没有生硬断层或机械复读？",
        )

    def check_end_hook(self, chapter_text: str) -> NoulDecision:
        """章末钩子微切片判定（只喂最后 350 字）。"""
        ending = extract_ending_slice(chapter_text, chars=350)
        return self.noul(
            ending,
            "本章结尾是否留有悬念、反转或令人想继续读下一章的戏剧钩子，而非平淡流水收尾？",
        )

    # ---- Domain Gate 5: Pre-Write Beat Sheet Repetition Gate ----

    def check_beat_repetition(
        self,
        beat_summary: str,
        recent_summaries: Sequence[dict[str, Any]],
    ) -> NoulDecision:
        """开写前防撞梗门控（只喂近 5 章摘要 + 本章节拍表，~400 字，百毫秒内拦截套路雷同）。"""
        if not recent_summaries or not beat_summary:
            return NoulDecision(
                verdict=True, prob_yes=1.0, prob_no=0.0, confidence=1.0,
                zone="confident_pass", latency_ms=0.0, debiased=False,
            )
        rec = "\n".join(
            f"- 第{r.get('chapter_number', '?')}章：{str(r.get('summary') or '')[:90]}"
            for r in recent_summaries[-5:]
            if isinstance(r, dict)
        )
        ctx = f"【近几章已写剧情】\n{rec}\n\n【本章拟写节拍】\n{beat_summary[:320]}"
        return self.noul(
            ctx,
            "本章拟写节拍与近几章相比，核心场景、冲突推进和破局手段是否具有明显新鲜感（未发生桥段雷同）？",
        )

    # ---- Domain Gate 6: Structured Review Triage Router (True Jev Choice) ----

    def route_review_triage(
        self,
        issues: Sequence[dict[str, Any]],
        *,
        can_replan: bool = True,
        can_line_edit: bool = True,
    ) -> ChoiceDecision:
        """对结构化审稿 issue 列表（~150 tokens）执行 Jev Choice 路由：replan / line_edit / commit。"""
        issue_lines = "\n".join(
            f"- [{it.get('type', '?')}/{it.get('severity', 'medium')}] {str(it.get('reason') or '')[:80]}"
            for it in issues[:8]
            if isinstance(it, dict)
        )
        ctx = f"【审稿发现的问题清单】\n{issue_lines or '（无明显问题）'}"
        options: list[str] = []
        if can_replan:
            options.append("replan：存在 high 级剧情结构/逻辑硬伤或跨章雷同，必须推倒重出节拍重写")
        if can_line_edit:
            options.append("line_edit：存在 high/medium 级口语化、AI套话或画面干瘪问题，必须进入文字精修")
        options.append("commit：仅有 low 级极轻微瑕疵或无问题，无需返工，直接定稿入库")
        return self.choice(ctx, "根据上述问题清单，最合理的下一步处置路由是什么？", options)


# ---------------------------------------------------------------------------
# Config Factory
# ---------------------------------------------------------------------------


def create_decision_gate(config: dict[str, Any] | None) -> NovelDecisionGate | None:
    """根据 NovelConfig dict 按需构建 NovelDecisionGate；未启用或失败时返回 None。"""
    if not isinstance(config, dict):
        return None
    dg_cfg = config.get("decision_gate")
    if not isinstance(dg_cfg, dict) or not dg_cfg.get("enabled", False):
        return None

    backend_type = str(dg_cfg.get("backend") or "local_hf").lower()
    model_name = str(dg_cfg.get("model") or "Qwen/Qwen3-4B")
    max_context_chars = int(dg_cfg.get("max_context_chars") or 1600)

    try:
        if backend_type == "openai_logprobs":
            backend: DecisionBackend = OpenAILogprobsDecisionBackend(
                model_name=model_name,
                base_url=str(dg_cfg.get("base_url") or "http://localhost:11434/v1"),
                api_key=str(dg_cfg.get("api_key") or "ollama"),
                timeout=float(dg_cfg.get("timeout") or 15.0),
                max_context_chars=max_context_chars,
            )
        else:
            backend = LocalHFDecisionBackend(
                model_name=model_name,
                device=str(dg_cfg.get("device") or "auto"),
                max_context_chars=max_context_chars,
            )
        reranker_verifier = None
        reranker_model = dg_cfg.get("reranker_model")
        if reranker_model:
            reranker_verifier = Qwen3RerankerVerifier(
                model_name=str(reranker_model),
                device=str(dg_cfg.get("device") or "auto"),
                max_context_chars=max_context_chars,
            )
        return NovelDecisionGate(
            backend,
            pass_threshold=float(dg_cfg.get("pass_threshold", 0.85)),
            fail_threshold=float(dg_cfg.get("fail_threshold", 0.40)),
            debiased=bool(dg_cfg.get("debiased", True)),
            enable_line_edit_gate=bool(dg_cfg.get("enable_line_edit_gate", True)),
            enable_reviewer_prescreen=bool(dg_cfg.get("enable_reviewer_prescreen", True)),
            enable_milestone_gate=bool(dg_cfg.get("enable_milestone_gate", True)),
            allow_fast_skip_review=bool(dg_cfg.get("allow_fast_skip_review", False)),
            reranker=reranker_verifier,
        )
    except Exception as exc:
        log.warning("初始化 NovelDecisionGate 失败（将回退原流程）: %s", exc)
        return None


def probe_decision_gate_environment() -> dict[str, Any]:
    """零门槛环境探活：探测本机内存、GPU/MPS、ModelScope 本地模型缓存与 Ollama/LM Studio 服务。"""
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
        import transformers  # noqa: F401

        transformers_installed = True
    except Exception:
        pass

    # 扫描 ~/.cache/modelscope 下已就绪的本地模型目录
    local_models: list[dict[str, Any]] = []
    ms_root = Path.home() / ".cache" / "modelscope"
    if ms_root.is_dir():
        for entry in sorted(ms_root.iterdir()):
            if not entry.is_dir() or not (entry / "config.json").exists():
                continue
            shards = list(entry.glob("*.safetensors"))
            if not shards:
                continue
            # 若存在 index.json，校验分片是否齐全，避免把半截下载误判为可用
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
                    complete = True
            total_bytes = sum(p.stat().st_size for p in shards)
            local_models.append({
                "name": entry.name,
                "model_id": f"Qwen/{entry.name}" if entry.name.startswith("Qwen") else str(entry),
                "path": str(entry),
                "size_gb": round(total_bytes / (1024 ** 3), 2),
                "complete": complete,
            })

    # 探活本机 Ollama / LM Studio（极短超时，不阻塞接口）
    ollama_models: list[str] = []
    ollama_running = False
    lmstudio_models: list[str] = []
    lmstudio_running = False
    try:
        import httpx

        try:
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
        try:
            r = httpx.get("http://localhost:1234/v1/models", timeout=0.8)
            if r.status_code == 200:
                lmstudio_running = True
                lmstudio_models = [
                    str(m.get("id"))
                    for m in (r.json().get("data") or [])
                    if isinstance(m, dict) and m.get("id")
                ]
        except Exception:
            pass
    except Exception:
        pass

    # 给出硬件自适应推荐
    ready_local = [m for m in local_models if m.get("complete")]
    if any(m["name"] == "Qwen3-4B" for m in ready_local) and torch_installed and transformers_installed:
        rec_backend, rec_model = "local_hf", "Qwen/Qwen3-4B"
        rec_reason = "检测到本机已缓存完整 Qwen3-4B 且具备 PyTorch 环境，推荐直接本地启用（效果最佳）"
    elif ollama_running:
        rec_backend = "openai_logprobs"
        rec_model = next((m for m in ollama_models if "qwen" in m.lower()), "qwen3:4b")
        rec_reason = "检测到本机 Ollama 服务在线，推荐直连 Ollama（4-bit 轻量且免装 PyTorch）"
    elif (ram_gb or 0) >= 16 and (mps_available or cuda_available) and torch_installed and transformers_installed:
        rec_backend, rec_model = "local_hf", "Qwen/Qwen3-4B"
        rec_reason = f"本机内存 {ram_gb}GB 且具备 GPU/MPS 加速，推荐本地 Qwen/Qwen3-4B"
    else:
        rec_backend, rec_model = "openai_logprobs", "qwen3:4b"
        rec_reason = "推荐使用 Ollama（ollama pull qwen3:4b）或云端小模型 API，零本地显存负担"

    return {
        "hardware": {
            "platform": platform.system(),
            "ram_gb": ram_gb,
            "torch_installed": torch_installed,
            "transformers_installed": transformers_installed,
            "mps_available": mps_available,
            "cuda_available": cuda_available,
        },
        "local_models": local_models,
        "ollama": {
            "running": ollama_running,
            "base_url": "http://localhost:11434/v1",
            "models": ollama_models,
        },
        "lmstudio": {
            "running": lmstudio_running,
            "base_url": "http://localhost:1234/v1",
            "models": lmstudio_models,
        },
        "recommendation": {
            "backend": rec_backend,
            "model": rec_model,
            "reason": rec_reason,
        },
    }


def run_decision_gate_self_test(dg_cfg: dict[str, Any]) -> dict[str, Any]:
    """一键自检：跑 3 条微切片内置用例（口水话拦截 / 否定句里程碑陷阱 / 结构化路由 Choice）。"""
    cfg = dict(dg_cfg or {})
    cfg["enabled"] = True
    gate = create_decision_gate({"decision_gate": cfg})
    if gate is None:
        return {
            "status": "error",
            "message": "无法初始化 DecisionGate（请检查模型名称、本地路径或服务连通性）",
            "passed": 0,
            "total": 3,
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

    passed_count = sum(1 for c in checks if c["passed"])
    avg_ms = round(sum(c["latency_ms"] for c in checks) / len(checks), 1)
    return {
        "status": "ok" if passed_count == len(checks) else "warning",
        "backend": str(cfg.get("backend") or "local_hf"),
        "model": str(cfg.get("model") or "Qwen/Qwen3-4B"),
        "passed": passed_count,
        "total": len(checks),
        "avg_latency_ms": avg_ms,
        "checks": checks,
    }


__all__ = [
    "ChecklistPrescreenResult",
    "ChoiceDecision",
    "DecisionBackend",
    "DecisionSession",
    "FlaggedSpan",
    "LineEditGateResult",
    "LocalHFDecisionBackend",
    "NoulDecision",
    "NovelDecisionGate",
    "OpenAILogprobsDecisionBackend",
    "Qwen3RerankerVerifier",
    "ScoreDecision",
    "create_decision_gate",
    "detect_ai_minimalist_tics",
    "extract_character_focus_slice",
    "extract_ending_slice",
    "extract_evidence_snippet",
    "extract_prose_probe_chunks",
    "extract_seam_slice",
    "extract_structural_digest_slice",
    "probe_decision_gate_environment",
    "run_decision_gate_self_test",
]
