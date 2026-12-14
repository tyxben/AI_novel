"""Writer post-processing helpers (extracted from Writer agent).

Pure post-processing functions that take raw chapter / scene text and
return cleaned text. None of these touch LLM or state — they're string
transforms only. Centralised here so:

* Writer.generate_chapter / rewrite_chapter / polish_chapter call them
  in the inner write loop (per-scene + chapter-level)
* The ``post_writer`` graph node calls ``sanitize_chapter_text`` as a
  chapter-level safety pass after Writer emits raw text
* Tests can import them directly without instantiating Writer

Functions:

* :func:`sanitize_chapter_text` — strip game-UI brackets / stat changes
* :func:`dedup_paragraphs` — three-tier paragraph dedup against earlier scenes
* :func:`check_character_names` — placeholder substitution + unknown-name warnings
* :func:`trim_to_hard_cap` — last-resort length enforcement at sentence boundaries

Backward compatibility:
    ``src/novel/agents/writer.py`` keeps thin wrappers
    (``_sanitize_chapter_text`` module alias and ``_deduplicate_paragraphs``
    / ``_check_character_names`` / ``_trim_to_hard_cap`` instance/static
    methods) so the ~30 existing tests that hit them via ``Writer`` /
    ``writer.X`` keep working.
"""

from __future__ import annotations

import logging
import re as _re
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from src.novel.models.character import CharacterProfile

log = logging.getLogger("novel")


# ---------------------------------------------------------------------------
# Sanitize: strip game-UI elements
# ---------------------------------------------------------------------------

# Patterns for system UI elements that should not appear in narrative text
SYSTEM_UI_PATTERNS = [
    # Bracketed system messages: 【...】
    _re.compile(r"【[^】]{1,80}】"),
    # Loyalty/stat changes: 忠诚度：71→79, 兵煞值+8
    _re.compile(r"[一-龥]{2,8}[:：]\s*\d+\s*[→\-+]\s*\d+"),
    _re.compile(r"[一-龥]{2,8}\s*[+\-]\s*\d+\s*$", _re.MULTILINE),
]

# Allowlist of system messages that ARE part of the story (system-cultivation novel)
# These get kept; everything else gets stripped
SYSTEM_UI_ALLOWLIST = {
    "【叮！】",  # iconic system notification
}


def sanitize_chapter_text(text: str) -> str:
    """Strip game-UI elements from generated chapter text.

    The Writer sometimes leaks system messages, stat displays, and other
    game-UI elements into the narrative. This filter removes them while
    preserving allowlisted iconic markers like 【叮！】.
    """
    if not text:
        return text

    cleaned_lines = []
    for line in text.split("\n"):
        original = line

        def _strip_brackets(m: _re.Match) -> str:
            return m.group() if m.group() in SYSTEM_UI_ALLOWLIST else ""

        line = SYSTEM_UI_PATTERNS[0].sub(_strip_brackets, line)
        line = SYSTEM_UI_PATTERNS[1].sub("", line)
        line = SYSTEM_UI_PATTERNS[2].sub("", line)
        if line.strip() or not original.strip():
            cleaned_lines.append(line)

    result = "\n".join(cleaned_lines)
    result = _re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


# ---------------------------------------------------------------------------
# Hard-cap trimming: last-resort length enforcement
# ---------------------------------------------------------------------------


def trim_to_hard_cap(text: str, hard_cap: int, target: int) -> str:
    """超过 hard_cap 时，回退到 hard_cap 内最近的句末标点处截断。

    DeepSeek 实测对 prompt 字数约束完全无视（见 memory novel-length-control-floor），
    soft_max_chars 只能阻止续写扩张，但首轮就超长时无能为力。本函数是最后一道
    执行层。

    策略：从 hard_cap 位置向前扫，找到最后一个句末标点（。！？!?）。命中后顺带
    把紧随其后的闭合引号/括号 ("'」』）】) 一起带出，最多带 4 个（避免极端连续
    闭合标点导致 cut 越过 hard_cap 太多）。若窗口内没有句末标点（极少），硬切到
    hard_cap。下界 floor = hard_cap // 2，保证至少保留半数硬上限的内容。

    Note: 中文 "……"（省略号）刻意排除在 sentence_end 之外，因为它常用作句中
    悬念（"至于林炎……"），切在那里会留下明显残句。

    防御性：hard_cap <= 0 或空输入直接原样返回（避免数值误配传播）。
    """
    if hard_cap <= 0 or not text:
        return text

    if len(text) <= hard_cap:
        return text

    sentence_end = "。！？!?"
    closing = "\"'」』）】"
    floor = hard_cap // 2
    cut = -1
    i = hard_cap
    while i > floor:
        if text[i - 1] in sentence_end:
            j = i
            while j < len(text) and j - i < 4 and text[j] in closing:
                j += 1
            cut = j
            break
        i -= 1

    if cut == -1:
        cut = hard_cap

    trimmed = text[:cut].rstrip()
    log.info(
        "[trim] 文本超长裁剪：%d 字 → %d 字 (target=%d, hard_cap=%d)",
        len(text), len(trimmed), target, hard_cap,
    )
    return trimmed


# ---------------------------------------------------------------------------
# Paragraph deduplication: three-tier dedup against earlier scenes
# ---------------------------------------------------------------------------

DEDUP_HARD_DELETE = 0.6   # ≥60% 句子完全相同 → 删除整段（确定是照搬）
DEDUP_STRIP_OVERLAP = 0.4  # ≥40% → 只删重复句，保留独有句（混合段）


def dedup_paragraphs(new_text: str, previous_texts: list[str]) -> str:
    """分级去重：区分"照搬"和"正常承接"。

    三级处理：
    - ≥60% 句子完全相同 → 删除整段（确定是照搬废段）
    - ≥40% 句子重复 → 只剥离重复句，保留独有内容（混合段）
    - <40% → 不处理（正常的叙事呼应和承接）
    """
    if not previous_texts:
        return new_text

    all_previous = "\n\n".join(previous_texts)

    prev_sentences: set[str] = set()
    for sent in _re.split(r"[。！？!?\n]", all_previous):
        s = sent.strip()
        if len(s) >= 6:
            prev_sentences.add(s)

    if not prev_sentences:
        return new_text

    paragraphs = new_text.split("\n\n")
    kept: list[str] = []
    hard_deleted = 0
    stripped = 0

    for para in paragraphs:
        raw_sentences = _re.split(r"(?<=[。！？!?\n])", para)
        para_sentences = {
            s.strip()
            for s in _re.split(r"[。！？!?\n]", para)
            if len(s.strip()) >= 6
        }

        if not para_sentences:
            kept.append(para)
            continue

        overlap = para_sentences & prev_sentences
        ratio = len(overlap) / len(para_sentences)

        if ratio >= DEDUP_HARD_DELETE:
            hard_deleted += 1
            log.warning(
                "去重[删除]：整段照搬前文（%d/%d句重复，%.0f%%）",
                len(overlap), len(para_sentences), ratio * 100,
            )
            continue

        elif ratio >= DEDUP_STRIP_OVERLAP:
            unique_parts: list[str] = []
            for raw_sent in raw_sentences:
                clean = raw_sent.strip()
                sent_core = _re.sub(r"[。！？!?\n]", "", clean).strip()
                if len(sent_core) >= 6 and sent_core in overlap:
                    continue
                if clean:
                    unique_parts.append(clean)
            if unique_parts:
                stripped += 1
                kept.append("".join(unique_parts))
                log.info(
                    "去重[剥离]：保留独有内容，移除%d句重复",
                    len(overlap),
                )
            else:
                hard_deleted += 1
            continue

        else:
            kept.append(para)

    if hard_deleted > 0 or stripped > 0:
        log.info(
            "场景去重完成：删除%d段，剥离%d段",
            hard_deleted, stripped,
        )

    return "\n\n".join(kept)


# ---------------------------------------------------------------------------
# Character name check: placeholder substitution + unknown-name warnings
# ---------------------------------------------------------------------------

_PLACEHOLDER_PATTERN = _re.compile(
    r"(?:角色|人物|女学生|男学生|学生|老人|男子|女子|男人|女人|少年|少女|青年)"
    r"[A-Za-z0-9甲乙丙丁]"
)

_DIALOGUE_NAME_PATTERN = _re.compile(
    r'(?:^|[。！？!?\n""\s])([^\s。！？!?\n""]{1,4})'
    r"(?:说|问|喊|叫|答|道|笑|哭|吼|嚷|叹|骂|低声|冷笑|咬牙|"
    r"转身|走|站|蹲|跑|看|盯|抬头|回头)"
)

_NOT_NAMES = {
    "他", "她", "它", "我", "你", "谁", "这", "那", "什么",
    "大家", "所有人", "众人", "两人", "三人", "几个人",
    "对方", "自己", "彼此", "有人", "没人", "别人",
    "然后", "突然", "忽然", "于是", "但是", "因为",
    "一个", "两个", "这个", "那个",
}

_PRONOUN_PREFIXES = {"他", "她", "它", "我", "你"}

# Unicode 弯引号 + ASCII 直引号 + CJK 括号
_QUOTE_STRIP = (
    "\"'"
    "“”‘’"
    "「」『』【】"
)

_PROFESSION_PATTERN = _re.compile(
    r"^(?:收银员|保安|老板|司机|医生|护士|警察|服务员|店员|摊主|老头|中年|年轻)"
)

# 高置信度纯姓氏集合（严格剔除高频构词字如 边/黎/任/雷/凌/宗/符/金/江/计/许/张/施/毕/索/松/甘/陆/周/卫/齐/顾/莫 等，
# 避免把“天边青山”“黎明远处”“惊雷震天”“凌青云之志”误判为姓氏漂移）
_UNAMBIGUOUS_SURNAMES: frozenset[str] = frozenset(
    "赵孙李吴郑王冯陈褚蒋沈韩杨朱秦尤吕孔曹魏陶姜戚谢邹喻"
    "柏窦苏潘葛奚范彭韦昌苗凤俞袁柳鲍史唐费廉岑薛贺倪汤滕殷罗"
    "郝邬傅卞伍卜孟黄穆萧尹姚邵湛汪祁禹狄臧戴宋茅庞熊"
    "屈项祝董梁杜阮闵季麻贾娄郭梅林刁钟徐邱骆蔡田樊胡霍"
    "虞柯卢裘缪邓郁杭洪崔龚嵇邢裴荀甄芮储靳汲糜巫焦"
    "郗栾厉符刘詹束蓟宿蒲邰鄂咸赖卓蔺屠蒙乔胥莘翟谭贡姬冉宰郦雍"
    "桑桂扈冀晏柴瞿阎慕茹宦廖庾耿寇聂晁勾敖訾阚饶鞠蒯荆竺逯桓"
)

# 常见 2 字称谓/职衔后缀：避免把“叶长老”“沈公子”“钱掌柜”当成“姓 + 名”
_HONORIFIC_SUFFIXES: frozenset[str] = frozenset({
    "长老", "公子", "先生", "掌柜", "师兄", "师姐", "师弟", "师妹", "师父", "师傅",
    "姑娘", "小姐", "夫人", "大人", "将军", "真君", "真人", "老祖", "掌门", "宗主",
    "管事", "执事", "长官", "博士", "老板", "经理", "医生", "教授", "局长", "队长",
    "书记", "主任", "道长", "大师", "前辈", "晚辈", "大侠", "仙子", "仙君", "圣女",
    "神子", "太子", "王爷", "殿下", "陛下", "少爷", "少主", "门主", "堂主", "阁主",
    "盟主", "护法", "统领", "侍卫", "账房", "掌事", "楼主", "庄主", "帮主",
})


def fix_surname_drift(
    text: str,
    canonical_names: list[str] | set[str],
    all_known_names: set[str] | None = None,
) -> str:
    """安全修复 LLM 偶发的“同名异姓”3 字人名漂移（例如人设为「谢无咎」，正文错写为「姜无咎」）。

    多重防误伤护栏：
    1. 仅用正式角色本名 ``canonical_names``（不含别名）建索引，跳过以称谓/职衔结尾的名字（如“叶长老”“沈公子”）；
    2. 仅对该 2 字名在已知角色中唯一时启用（存在同名配角时不自动替换）；
    3. 必须满足左边界 ``(?<![\\u4e00-\\u9fff])``（前字须为句首/标点/引号/空白），防止截断“天边青山”“惊雷震天”等词；
    4. 首字须在低歧义纯姓氏表 ``_UNAMBIGUOUS_SURNAMES`` 内，且组合后不在 ``all_known_names`` 中；
    5. 高置信触发：仅当本名 ``canonical`` 在本章也出现过，或同一漂移名在左边界处出现 ≥2 次时才自动替换；
       孤立单次命中仅记录 warning，绝不静默误改正常正文。
    """
    if not text or not canonical_names:
        return text

    known_all = set(all_known_names or set()) | set(canonical_names)

    # 统计全部已知 3 字人名（含外部并入的已知人名）对应的 2 字名，防同名异姓真实配角被误合并
    given_to_all: dict[str, set[str]] = {}
    for name in known_all:
        if len(name) == 3 and all("\u4e00" <= ch <= "\u9fff" for ch in name):
            given = name[1:]
            if given in _HONORIFIC_SUFFIXES:
                continue
            given_to_all.setdefault(given, set()).add(name)

    canonical_set = set(canonical_names)
    for given, fulls in given_to_all.items():
        if len(fulls) != 1:
            continue  # 存在多位同名角色（如兄弟/宗族）时不自动替换
        canonical = next(iter(fulls))
        if canonical not in canonical_set:
            continue  # 仅对正式本名启用，不对 alias 启用
        canonical_surname = canonical[0]
        # 严格左边界：前一个字符不能是汉字
        pattern = _re.compile(rf"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]){_re.escape(given)}")
        drift_counts: dict[str, int] = {}
        for m in pattern.finditer(text):
            surname = m.group(1)
            candidate = surname + given
            if surname == canonical_surname or candidate in known_all:
                continue
            if surname in _UNAMBIGUOUS_SURNAMES:
                drift_counts[candidate] = drift_counts.get(candidate, 0) + 1

        canonical_present = canonical in text
        for drifted, cnt in sorted(drift_counts.items()):
            if canonical_present or cnt >= 2:
                # 仅替换满足左边界的出现点
                replace_pat = _re.compile(rf"(?<![\u4e00-\u9fff]){_re.escape(drifted)}")
                text = replace_pat.sub(canonical, text)
                log.warning(
                    "角色名校验：检测到同名异姓漂移「%s」(x%d, 本名同章=%s) → 已自动校正为「%s」",
                    drifted,
                    cnt,
                    canonical_present,
                    canonical,
                )
            else:
                log.warning(
                    "角色名校验：疑似同名异姓漂移「%s」(单次且本名「%s」未在本章出现)，仅告警不自动替换",
                    drifted,
                    canonical,
                )
    return text


def check_character_names(
    text: str,
    characters: "list[CharacterProfile]",
    extra_known_names: list[str] | set[str] | None = None,
) -> str:
    """检测并修复场景文本中的角色名称问题。

    四层校验：
    1. 检测占位符（角色A、女学生B、老人C 等），替换为已知角色名
    2. 同名异姓漂移安全校正（仅针对正式 3 字本名、严格左边界 + 高置信条件）
    3. 扫描对话引语中的未知人名，记录警告
    4. 检测中文人名模式，发现白名单外的新名字时警告
    """
    if not text or not characters:
        return text

    canonical_names: list[str] = []
    known_names: set[str] = set(extra_known_names or ())
    for c in characters:
        canonical_names.append(c.name)
        known_names.add(c.name)
        if c.alias:
            known_names.update(c.alias)

    # --- 层1: 占位符检测与替换 ---
    placeholders_found = _PLACEHOLDER_PATTERN.findall(text)
    if placeholders_found:
        log.warning(
            "角色名校验：检测到占位符称呼 %s，应使用具体角色名",
            placeholders_found,
        )
        for ph in set(placeholders_found):
            type_keyword = _re.sub(r"[A-Za-z0-9甲乙丙丁]$", "", ph)
            candidates: list[str] = []
            for c in characters:
                if type_keyword in ("女学生", "学生", "少女") and c.gender == "女":
                    candidates.append(c.name)
                elif type_keyword in ("男学生", "学生", "少年") and c.gender == "男":
                    candidates.append(c.name)
                elif type_keyword in ("老人",) and c.age >= 55:
                    candidates.append(c.name)
                elif type_keyword in ("男子", "男人", "青年") and c.gender == "男":
                    candidates.append(c.name)
                elif type_keyword in ("女子", "女人") and c.gender == "女":
                    candidates.append(c.name)
            if len(candidates) == 1:
                text = text.replace(ph, candidates[0])
                log.info("角色名校验：占位符「%s」→「%s」", ph, candidates[0])

    # --- 层1.5: 同名异姓漂移安全校正（仅用正式本名，alias/extra 进白名单保护） ---
    text = fix_surname_drift(text, canonical_names, all_known_names=known_names)

    # --- 层2: 未知人名检测 ---
    matches = _DIALOGUE_NAME_PATTERN.findall(text)
    unknown_names: set[str] = set()
    for name_candidate in matches:
        name_candidate = name_candidate.strip(_QUOTE_STRIP)
        if not name_candidate or len(name_candidate) < 2:
            continue
        if name_candidate in _NOT_NAMES:
            continue
        # 代词前缀剥离：若候选以单字代词开头，整体跳过
        if name_candidate[0] in _PRONOUN_PREFIXES:
            continue
        is_known = False
        for kn in known_names:
            if name_candidate == kn or name_candidate in kn or kn in name_candidate:
                is_known = True
                break
        if not is_known:
            if not _PROFESSION_PATTERN.match(name_candidate):
                unknown_names.add(name_candidate)

    if unknown_names:
        log.warning(
            "角色名校验：检测到白名单外的角色名 %s（合法名单：%s）",
            unknown_names, known_names,
        )

    return text


__all__ = [
    "sanitize_chapter_text",
    "trim_to_hard_cap",
    "dedup_paragraphs",
    "fix_surname_drift",
    "check_character_names",
    "SYSTEM_UI_PATTERNS",
    "SYSTEM_UI_ALLOWLIST",
    "DEDUP_HARD_DELETE",
    "DEDUP_STRIP_OVERLAP",
]
