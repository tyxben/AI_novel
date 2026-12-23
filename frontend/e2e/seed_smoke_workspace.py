#!/usr/bin/env python3
"""Deterministic, 100% offline fixture seeder for AI_novel Playwright E2E smoke tests.

Usage:
    python3 frontend/e2e/seed_smoke_workspace.py <workspace_dir>

Creates an isolated temporary workspace containing:
  1. Sample novel ``novel_e2e_smoke`` ("青萍清算录", 3 realistic Chinese chapters)
  2. Sample 10-slide IP pitch deck ``ppt_e2e_smoke`` (real .pptx + slides.json + checkpoint.json)
  3. Clean isolated paths for ``usage.db`` and ``.novel-video/tasks.db``
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure repo root is importable regardless of current working directory
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


NOVEL_ID = "novel_e2e_smoke"
PPT_ID = "ppt_e2e_smoke"


CHAPTERS: list[dict[str, Any]] = [
    {
        "chapter_number": 1,
        "title": "查封令下",
        "goal": "沈砚持青萍宗查封令接管外门库房，当众拆穿赵虎虚报灵石利息的账目。",
        "mood": "紧张对峙",
        "key_events": ["青萍宗外门库房查封", "沈砚核对旧账", "赵虎率众施压"],
        "full_text": (
            "霜降未过，青萍宗外门库房的铜锁上便贴了一纸朱砂查封令。"
            "沈砚推开吱呀作响的木门，袖中算盘珠子轻响三声，目光稳稳落在大堂正中的红漆柜台上。\n\n"
            "“沈账房，你不过是个外门记账的小吏，也敢封我赵虎的灵石契？”"
            "赵虎一脚踩在长凳上，腰间铁尺敲得桌面震颤，身后四名随从齐齐逼近半步。\n\n"
            "沈砚不慌不忙，翻开手里泛黄的青皮总账，指尖点在第三页折角处："
            "“赵管事，去年秋分宗门向你借中品灵石三百块，契书明写年息三成，为何账册上却记成了月息三成？"
            "短短十二个月，利滚利竟变成了四千二百块，这笔账若不核清，今日谁也别想从库房搬走半箱丹材。”\n\n"
            "廊下原本看热闹的弟子顿时哗然。丹阁女修苏清禾抱剑立在石阶旁，轻声道："
            "“沈砚说得没错，丹阁上月入库的九转凝露丹明明抵了六百灵石，赵管事的收据却压在袖底没入账。”\n\n"
            "赵虎脸色骤沉，袖中灵光暗涌，却听见山门方向忽然传来三声急促的钟鸣——"
            "传功长老亲自发出的清查令，竟已提前半个时辰送抵外门！"
        ),
    },
    {
        "chapter_number": 2,
        "title": "息不过本",
        "goal": "沈砚与苏清禾联手建立复式账本，以仙盟律例“息不过本”反制债主，稳住丹阁人心。",
        "mood": "智斗反转",
        "key_events": ["建立复式清算册", "援引仙盟息不过本条文", "苏清禾提供丹阁原始单据"],
        "full_text": (
            "油灯挑亮至三更，账房长案上铺开十二卷新裁的宣纸。"
            "沈砚提笔在纸首写下“青萍宗资产负债清查总表”，左右两栏分别列出灵田、丹炉、矿脉与历年欠条。\n\n"
            "苏清禾将一叠盖有丹阁火漆印的领料单递到案前，眉梢仍带着几分担忧："
            "“赵虎背后连着赤焰商行，明日一早他们就会堵在议事堂门口逼迫宗门抵债。你真有把握把四千灵石压回本金？”\n\n"
            "“不是压回，是依法核减。”沈砚蘸墨圈出三笔重复计息的借据，声音沉静有力，"
            "“仙盟通商律第四十七条白纸黑字写着：凡宗门周转借贷，累算利息不得超过原本。"
            "况且赵虎私改契尾印泥，那枚朱印比正版少了半道云纹，只要当堂对验，这纸复利契书便当场作废。”\n\n"
            "话音未落，窗纸外忽然掠过一道疾风，一枚绑着黑布条的传音符钉在门框上。"
            "符纸燃起幽蓝微光，赵虎阴冷的嗓音在静夜中响起："
            "“沈砚，明日午时议事堂见，赤焰商行的大掌柜已经动身，看你那本破账册能护青萍宗几时！”"
        ),
    },
    {
        "chapter_number": 3,
        "title": "债权人夜会",
        "goal": "议事堂前夜，沈砚提前召集全部中小债权人召开清算会议，提出债转丹药分红方案破局。",
        "mood": "高燃破局",
        "key_events": ["夜会中小债权人", "推出债转股分红方案", "瓦解赵虎逼债联盟"],
        "full_text": (
            "距离午时对质还有六个时辰，青萍宗偏殿内却灯火通明。"
            "十七位中小药商与灵矿主挤满木椅，个个面色焦灼，交头接耳间满是对宗门倒闭的忧虑。\n\n"
            "沈砚站在高台前，将一份装订齐整的清算重组方案分派到众人手中："
            "“诸位若是跟着赵虎强行查封山门，青萍宗散伙拍卖，扣除赤焰商行的优先抵押，"
            "在座各位最多只能拿回两成本钱。”\n\n"
            "座下顿时一片吸气声。苏清禾随手掀开案上红布，露出三只灵气氤氲的白玉丹瓶："
            "“丹阁已改良清心聚灵丹方，每炉成丹率提升四成。只要宗门不停炉，三个月内即可回笼两千灵石。”\n\n"
            "沈砚接过话头，朗声道：“今日起，青萍宗设立透明共管账房，每月朔望公开营收流水。"
            "各位可将旧债转为丹阁优先分红凭证，本金分六期全额清偿，另加一成纯利红利。”\n\n"
            "沉默片刻，最年长的百草堂掌柜率先按下手印：“沈账房账目清晰，苏姑娘丹药扎实，这笔重组契我签！”"
            "转眼间十五枚红印落纸成盟，而此刻山道尽头，赵虎带着赤焰商行马车正踏霜而来，尚不知脚下退路已被悄然抽空。"
        ),
    },
]


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _clean_sqlite_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.exists():
            candidate.unlink()


def seed_workspace(workspace_dir: Path) -> dict[str, Any]:
    workspace_dir = workspace_dir.resolve()
    workspace_dir.mkdir(parents=True, exist_ok=True)

    # 1. Clean isolated DB paths so tests never touch ~/.novel-video/
    usage_db = workspace_dir / "usage.db"
    _clean_sqlite_files(usage_db)

    home_dot_dir = workspace_dir / ".novel-video"
    home_dot_dir.mkdir(parents=True, exist_ok=True)
    tasks_db = home_dot_dir / "tasks.db"
    _clean_sqlite_files(tasks_db)

    # 2. Seed sample novel: workspace/novels/novel_e2e_smoke/
    novel_dir = workspace_dir / "novels" / NOVEL_ID
    if novel_dir.exists():
        shutil.rmtree(novel_dir)
    chapters_dir = novel_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    now_iso = datetime.now(timezone.utc).isoformat()

    characters = [
        {
            "character_id": "char_shen_yan",
            "name": "沈砚",
            "role": "主角",
            "gender": "男",
            "age": 22,
            "appearance": "青衫束袖，眉目清峻，常佩一柄檀木铁珠算盘。",
            "personality": "冷静缜密、敢于破局、重诺守规",
            "background": "青萍宗外门账房出身，精通财务核算与仙盟律例，临危受命接管破产宗门清算事务。",
            "ability": "铁算洞察术、复式灵账推演、阵法资源调度",
            "status": "active",
        },
        {
            "character_id": "char_su_qinghe",
            "name": "苏清禾",
            "role": "女主",
            "gender": "女",
            "age": 21,
            "appearance": "素白道袍外罩淡青披帛，腰悬寒玉短剑与丹囊。",
            "personality": "外冷内热、务实果敢、护短重义",
            "background": "青萍宗丹阁首席女修，掌握改良丹方与原始库房单据，是沈砚重组宗门的核心盟友。",
            "ability": "九转凝露炼丹术、青莲剑诀",
            "status": "active",
        },
        {
            "character_id": "char_zhao_hu",
            "name": "赵虎",
            "role": "反派",
            "gender": "男",
            "age": 34,
            "appearance": "玄褐锦袍，浓眉阔口，常持一柄刻纹铁尺。",
            "personality": "嚣张跋扈、精于算计、恃强凌弱",
            "background": "赤焰商行派驻青萍宗的收债管事，借虚假复利企图吞并宗门灵脉与丹阁。",
            "ability": "赤焰掌力、铁尺镇压术",
            "status": "active",
        },
    ]

    world_setting = {
        "era": "灵气复苏后的仙盟商贸纪元",
        "location": "东洲青萍山脉与赤焰商贸坊市",
        "power_system": "炼气、筑基、金丹、元婴四境，以灵石与丹药驱动修炼资源流转",
        "rules": [
            "仙盟通商律规定借贷息不过本，私改契印者契书无效",
            "宗门若连续三季资不抵债将被摘牌除名并拍卖山门灵脉",
        ],
        "summary": "宗门财政与修炼资源高度绑定，账目合规与丹药产能决定门派存亡。",
    }

    outline = {
        "template": "cyclic_upgrade",
        "main_storyline": "外门账房沈砚接手濒临破产的青萍宗，联手丹阁女修苏清禾，以审计清算与重组方案反制赤焰商行债主赵虎，重振宗门。",
        "volumes": [
            {
                "volume_number": 1,
                "title": "第一卷：青萍清账",
                "summary": "从查封外门库房到债权人夜会重组，打响宗门翻身第一战。",
                "start_chapter": 1,
                "end_chapter": 3,
            }
        ],
        "chapters": [
            {
                "chapter_number": ch["chapter_number"],
                "title": ch["title"],
                "goal": ch["goal"],
                "summary": ch["goal"],
                "mood": ch["mood"],
                "key_events": ch["key_events"],
            }
            for ch in CHAPTERS
        ],
    }

    novel_json = {
        "novel_id": NOVEL_ID,
        "title": "青萍清算录",
        "genre": "仙侠",
        "style_name": "webnovel.shuangwen",
        "theme": "基层小账房执掌破产宗门，以现代财务审计手段拆穿仙门飞升贷骗局",
        "synopsis": "青萍宗资不抵债濒临除名，外门账房沈砚手握查封令入主库房，联手丹阁女修苏清禾，与债主赵虎正面交锋，以铁算盘重写仙门规矩。",
        "author_name": "青萍笔客",
        "status": "in_progress",
        "target_words": 50000,
        "current_chapter": len(CHAPTERS),
        "published_chapters": [ch["chapter_number"] for ch in CHAPTERS],
        "created_at": now_iso,
        "updated_at": now_iso,
        "characters": characters,
        "world_setting": world_setting,
        "outline": outline,
    }
    _atomic_write_json(novel_dir / "novel.json", novel_json)

    for ch in CHAPTERS:
        num = ch["chapter_number"]
        text = ch["full_text"]
        ch_payload = {
            "chapter_number": num,
            "title": ch["title"],
            "full_text": text,
            "word_count": len(text),
            "status": "completed",
            "created_at": now_iso,
        }
        _atomic_write_json(chapters_dir / f"chapter_{num:03d}.json", ch_payload)
        (chapters_dir / f"chapter_{num:03d}.txt").write_text(text, encoding="utf-8")

    # 3. Seed real 10-slide IP pitch deck PPT at workspace/ppt/ppt_e2e_smoke/
    from src.ppt.novel_ip_deck import generate_novel_ip_deck

    ppt_root = workspace_dir / "ppt"
    ppt_target = ppt_root / PPT_ID
    if ppt_target.exists():
        shutil.rmtree(ppt_target)

    deck_res = generate_novel_ip_deck(
        novel_dir,
        output_workspace=workspace_dir,
        audience="影视制片方 / 出版编辑",
        theme="modern",
        decision_gate=None,
        use_asset_bible_stills=False,
    )

    generated_ppt_id = str(deck_res["project_id"])
    generated_dir = ppt_root / generated_ppt_id
    if generated_dir != ppt_target:
        shutil.move(str(generated_dir), str(ppt_target))

    # Normalize project_id to deterministic PPT_ID in slides.json and checkpoint.json
    slides_json_path = ppt_target / "slides.json"
    if slides_json_path.is_file():
        slides_data = json.loads(slides_json_path.read_text(encoding="utf-8"))
        if isinstance(slides_data, dict):
            slides_data["project_id"] = PPT_ID
            _atomic_write_json(slides_json_path, slides_data)

    ckpt_json_path = ppt_target / "checkpoint.json"
    if ckpt_json_path.is_file():
        ckpt_data = json.loads(ckpt_json_path.read_text(encoding="utf-8"))
        if isinstance(ckpt_data, dict):
            inner = ckpt_data.get("data")
            if isinstance(inner, dict):
                inner["project_id"] = PPT_ID
            _atomic_write_json(ckpt_json_path, ckpt_data)

    meta = {
        "workspace": str(workspace_dir),
        "novel_id": NOVEL_ID,
        "ppt_id": PPT_ID,
        "chapters": len(CHAPTERS),
        "slides": int(deck_res.get("slide_count", 10)),
        "usage_db": str(usage_db),
        "tasks_db": str(tasks_db),
    }
    _atomic_write_json(workspace_dir / "e2e_ids.json", meta)
    return meta


def main() -> int:
    if len(sys.argv) < 2:
        print(
            "Usage: python3 frontend/e2e/seed_smoke_workspace.py <workspace_dir>",
            file=sys.stderr,
        )
        return 2

    target = Path(sys.argv[1])
    meta = seed_workspace(target)
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
