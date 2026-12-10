#!/usr/bin/env python3
"""Zero-dependency batch validator & handoff verifier for drama-recreation scripts.

Design philosophy:
  Only enforces objective, zero-false-positive gates so it never over-corrects
  hit-drama pacing, rapid dialogue, or stylized characterization. Deep story
  rationalization (macro worldview, character personality/emotion, concrete
  causality, and recreation/fusion localization) is handled by Gate 2 semantic
  review in references/writing-gates.md.

Checks:
  G01 [FAIL] Industry-standard screenplay format & clean-body hygiene
             (scene headers, character lists, no spoken dialogue inside △ lines,
             no invalid speakers or bare VO/OS, no leaked breakdown/meta tags,
             no empty scenes or lazy omission placeholders).
  G02 [FAIL] Scene count & numbering continuity (both `1-1` ep-scene and
             `第001场` sequential numbering, plus optional `--prev` continuity).
  R01/F01 [FAIL] Reference entity leak guard (auto-extracts named characters
                 from `--ref` files + optional `source_entities` in `--plan`,
                 respecting user-specified retained terms).
  R02/F02 [FAIL] Literal copy guard (>=12 consecutive CJK/alnum chars matching
                 a `--ref` line, excluding boilerplate phrases & retained terms).
  R03 [WARN] Desensitized wash-copy radar (SequenceMatcher structural similarity
             >=0.60 after masking character names and numbers; advisory only).
  R04 [WARN] Reference-anchored dialogue cadence drift radar (compares spoken
             avg length, <=15-char fast-cut ratio, and >=60-char ratio against
             passed `--ref` scenes; advisory only, never FAIL).
  D01 [WARN] Anti-monologue-packing radar (flags >=85-char spoken / >=110-char OS
             lines and consecutive >=65-char spoken lectures; advisory only).
  R05 [FAIL/WARN] Recreation/fusion mapping presence & skeleton/post-write check.
  H01..H06 [FAIL/WARN] Gate 3 `--verify-handoff` artifact & index completeness.

Exit codes:
  0 = PASS or WARN only (no FAIL)
  1 = FAIL present
  2 = Usage / file error
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Regex patterns (aligned with references/script-format.md)
# ---------------------------------------------------------------------------

RE_DOC_BODY_MARKER = re.compile(r"^(?:##\s*)?三[．.、]\s*正文\s*$")
RE_EP_HEADER = re.compile(r"^(?:##\s*)?第\s*(\d+)\s*集(?:[【\[（(].*)?$")
RE_EP_SCENE_HEADER = re.compile(
    r"^(?:###\s*)?(\d+)\s*[-－—]\s*(\d+)\s+"
    r"(日|夜|清晨|黄昏|傍晚|黎明|午后|深夜|日夜未明|时间未明|稍后|次日|连续)\s+"
    r"(内|外|内外|内景|外景)\s*(.*)$"
)
RE_SEQ_SCENE_HEADER = re.compile(
    r"^(?:###\s*)?第\s*0*(\d+)\s*场\s+"
    r"(日|夜|清晨|黄昏|傍晚|黎明|午后|深夜|日夜未明|时间未明|稍后|次日|连续)\s+"
    r"(内|外|内外|内景|外景)\s*(.*)$"
)
# Looser header detector to catch malformed scene headers cleanly
RE_LOOSE_SCENE_PREFIX = re.compile(r"^(?:###\s*)?(?:(\d+)\s*[-－—]\s*(\d+)|第\s*0*(\d+)\s*场)\s+\S+")

RE_CHARS_LINE = re.compile(r"^(?:出场)?人物[：:]\s*(.+?)\s*$")
RE_SPEAKER_LINE = re.compile(
    r"^([^\s：:（）()△▲>【\[]{1,20})"
    r"(?:[（(]([^）)]{1,40})[）)])?"
    r"\s*([：:])\s*(.*)$"
)
RE_BARE_CHANNEL_SPEAKER = re.compile(r"^([^\s：:]{1,16})\s+(VO|OS|O\.S\.|V\.O\.)\s*[：:]", re.IGNORECASE)

# Spoken dialogue leaked inside △ action lines, while excluding screen text / signs / onomatopoeia
RE_DELTA_SPEECH = re.compile(
    r"^△(?![^“\"「『]*?(?:屏幕|手机|短信|微信|弹幕|字幕|招牌|牌匾|横幅|条幅|字条|纸条|信封|信纸|合同|协议|契约|公告|告示|热搜|标题|页面|界面|显示|写着|印着|刻着|弹出|消息))"
    r".{0,40}?(?:说道|喊道|骂道|笑道|哭道|问道|喝道|吼道|叫道|嘀咕道|冷声道|低声道|厉声道|怒道|回道|答道|开口道|说|喊|骂|吼|叫|嘀咕)\s*[：:，,]?\s*[“\"「『][^”\"」』]{2,}[”\"」』]"
)

RE_POLLUTION_LINES = (
    re.compile(r"^>\s*\[(?:技法|镜头语言|场功能|场情绪|节奏段|节拍|节拍结束|机制|看点)"),
    re.compile(r"^(?:SOURCE_TRACE|DIALOGUE_FUNCTION|SCENE_OBJECTIVE|EPISODE_PROMISE|BEAT)\s*[：:=]"),
    re.compile(r"^【(?:画面|动作|对话|台词|场景|人物|本集断章卡点|情绪流变|镜头)】"),
)

RE_LAZY_PLACEHOLDERS = (
    re.compile(r"[（(\[【]?\s*(?:此处省略|此处略|以下略|同上略|其余同理|省略若干|略去\d+|格式参照前文)"),
    re.compile(r"^(?:同上|……略……|\.{3,}略\.{3,})$"),
)

INVALID_SPEAKER_NAMES = {"人物", "出场人物", "角色", "主角", "反派", "配角", "内心", "独白", "心声"}

# Generic role titles excluded from auto-extracted reference named entities (R01)
GENERIC_ROLE_TITLES = {
    "旁白", "画外音", "众人", "群众", "路人", "围观群众", "围观者", "村民", "百姓",
    "保安", "保镖", "司机", "货车司机", "出租车司机", "经理", "大堂经理", "酒店经理",
    "老板", "老板娘", "掌柜", "小二", "店小二", "伙计", "服务员", "前台", "收银员",
    "医生", "护士", "主治医生", "律师", "法官", "法警", "警察", "民警", "队长",
    "记者", "主持人", "摄影师", "主播", "网友", "粉丝", "观众", "评委",
    "管家", "佣人", "保姆", "阿姨", "大妈", "大爷", "大叔", "老太太", "老爷子",
    "男人", "女人", "男子", "女子", "少年", "少女", "小孩", "孩子", "女孩", "男孩",
    "老师", "校长", "同学", "学生", "同事", "员工", "股东", "董事", "秘书", "助理",
    "邻居", "房东", "中介", "快递员", "外卖员", "厨师", "师傅", "大师",
    "丫鬟", "婢女", "婆子", "家丁", "小厮", "侍卫", "护卫", "官差", "衙役",
    "士兵", "将士", "太监", "公公", "宫女", "嬷嬷", "太医", "大夫", "郎中",
    "师父", "师兄", "师姐", "师弟", "师妹", "弟子", "长老", "掌门",
    "父亲", "母亲", "爸爸", "妈妈", "爷爷", "奶奶", "哥哥", "姐姐", "弟弟", "妹妹",
    "丈夫", "妻子", "老公", "老婆", "儿子", "女儿",
}

# Everyday spoken/action phrases excluded from R02 literal copy false positives
BOILERPLATE_PHRASES = {
    "你到底想干什么", "你这是什么意思", "这件事跟我没关系", "你不要太过分了",
    "你给我站住", "我跟你没什么好说的", "你以为你是谁", "你别敬酒不吃吃罚酒",
    "今天谁也救不了你", "你最好想清楚再说话", "这不可能绝对不可能", "给我把他赶出去",
    "把东西交出来", "你凭什么这么说", "我劝你识相一点", "你还有什么话好说",
    "全场一片哗然", "众人面面相觑", "所有人倒吸一口凉气", "空气瞬间凝固",
}

RE_NORM_STRIP = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
RE_NUMBER_TOKEN = re.compile(
    r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万亿]+)\s*"
    r"(?:万|亿|千|百)?(?:元|块|块钱|两|贯|文|银子|银票|铜板|美元|金币|灵石|年|个月|天|日|小时|分钟|秒|次|岁|分|成|斤|米|公里)?"
)
RE_INLINE_PAREN = re.compile(r"[（(][^）)]{1,40}[）)]")


@dataclass
class LineEntry:
    raw_line: int
    kind: str  # "action" | "dialogue" | "other"
    speaker: str = ""
    channel: str = ""
    text: str = ""
    raw: str = ""


@dataclass
class SceneEntry:
    raw_line: int
    header: str
    numbering_mode: str  # "ep-scene" | "seq-scene" | "unknown"
    ep_num: int | None = None
    scene_num: int | None = None
    ep_header_num: int | None = None
    location: str = ""
    characters_raw: str = ""
    characters: list[str] = field(default_factory=list)
    lines: list[LineEntry] = field(default_factory=list)


@dataclass
class ParsedScript:
    path: str
    scenes: list[SceneEntry] = field(default_factory=list)
    ep_headers: list[tuple[int, int]] = field(default_factory=list)  # (raw_line, ep_num)
    issues: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def clean_norm(text: str) -> str:
    return RE_NORM_STRIP.sub("", text)


def strip_markdown_bold(text: str) -> str:
    s = text.strip()
    if s.startswith("**") and s.endswith("**") and len(s) > 4:
        return s[2:-2].strip()
    return s


def parse_character_names(raw: str) -> list[str]:
    names: list[str] = []
    for part in re.split(r"[、,，/／\s]+", raw.strip()):
        token = RE_INLINE_PAREN.sub("", part).strip()
        token = re.sub(r"(?:若干|等人|等|众)$", "", token).strip()
        if token and token not in names:
            names.append(token)
    return names


def parse_script_text(content: str, path_label: str = "<memory>", *, is_reference: bool = False) -> ParsedScript:
    parsed = ParsedScript(path=path_label)
    lines = content.splitlines()

    # If a full project screenplay starts with "三． 正文", skip front matter
    start_idx = 0
    for idx, raw in enumerate(lines):
        if RE_DOC_BODY_MARKER.match(raw.strip()):
            start_idx = idx + 1
            break

    current_ep: int | None = None
    current_scene: SceneEntry | None = None
    in_body = False

    for line_no in range(start_idx + 1, len(lines) + 1):
        raw = lines[line_no - 1]
        stripped = raw.strip().lstrip("\ufeff").strip()
        if not stripped or stripped == "---":
            continue

        # Reference files may be 5-layer annotated breakdowns: strip blockquote annotations
        if is_reference and stripped.startswith(">"):
            continue
        if is_reference and stripped.startswith("# ") and not stripped.startswith("## "):
            continue

        # Check meta/annotation pollution in target scripts (G01)
        if not is_reference:
            polluted = any(pat.search(stripped) for pat in RE_POLLUTION_LINES)
            if polluted:
                parsed.issues.append({
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": f"纯净正文混入分析/批注或旧模板标签：{stripped[:50]}",
                })
                continue

            for lazy_pat in RE_LAZY_PLACEHOLDERS:
                if lazy_pat.search(stripped):
                    parsed.issues.append({
                        "severity": "FAIL",
                        "code": "G01",
                        "line": line_no,
                        "message": f"检测到偷懒省略占位符：{stripped[:50]}",
                    })
                    break

        m_ep = RE_EP_HEADER.match(stripped)
        if m_ep:
            current_ep = int(m_ep.group(1))
            parsed.ep_headers.append((line_no, current_ep))
            in_body = True
            continue

        m_es = RE_EP_SCENE_HEADER.match(stripped)
        if m_es:
            ep_n = int(m_es.group(1))
            sc_n = int(m_es.group(2))
            loc = m_es.group(5).strip()
            current_scene = SceneEntry(
                raw_line=line_no,
                header=stripped.lstrip("#").strip(),
                numbering_mode="ep-scene",
                ep_num=ep_n,
                scene_num=sc_n,
                ep_header_num=current_ep,
                location=loc,
            )
            parsed.scenes.append(current_scene)
            in_body = True
            continue

        m_ss = RE_SEQ_SCENE_HEADER.match(stripped)
        if m_ss:
            sc_n = int(m_ss.group(1))
            loc = m_ss.group(4).strip()
            current_scene = SceneEntry(
                raw_line=line_no,
                header=stripped.lstrip("#").strip(),
                numbering_mode="seq-scene",
                ep_num=current_ep,
                scene_num=sc_n,
                ep_header_num=current_ep,
                location=loc,
            )
            parsed.scenes.append(current_scene)
            in_body = True
            continue

        # Detect malformed scene header (starts with `1-1 ...` or `第001场 ...` but missing 日/夜 or 内/外)
        m_loose = RE_LOOSE_SCENE_PREFIX.match(stripped)
        if m_loose and not stripped.startswith("△") and "：" not in stripped and ":" not in stripped:
            if not is_reference:
                parsed.issues.append({
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": f"场头格式不规范（应含 `日/夜 内/外 地点`）：{stripped}",
                })
            ep_n = int(m_loose.group(1)) if m_loose.group(1) else current_ep
            sc_n = int(m_loose.group(2) or m_loose.group(3))
            mode = "ep-scene" if m_loose.group(1) else "seq-scene"
            current_scene = SceneEntry(
                raw_line=line_no,
                header=stripped.lstrip("#").strip(),
                numbering_mode=mode,
                ep_num=ep_n,
                scene_num=sc_n,
                ep_header_num=current_ep,
            )
            parsed.scenes.append(current_scene)
            in_body = True
            continue

        # Ignore top-level title line before any episode/scene starts
        if not in_body and (stripped.startswith("# ") or (stripped.startswith("《") and stripped.endswith("》"))):
            continue

        if current_scene is None:
            continue

        # Character list immediately following scene header
        m_ch = RE_CHARS_LINE.match(stripped)
        if m_ch and not current_scene.lines and not current_scene.characters_raw:
            current_scene.characters_raw = m_ch.group(1).strip()
            current_scene.characters = parse_character_names(current_scene.characters_raw)
            continue

        unbold = strip_markdown_bold(stripped) if is_reference else stripped

        # Action line △
        if unbold.startswith("△"):
            if not is_reference and RE_DELTA_SPEECH.match(unbold):
                parsed.issues.append({
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": f"`△` 画面动作行疑似混入人物口播台词，请拆为独立发言行：{unbold[:60]}",
                })
            current_scene.lines.append(
                LineEntry(raw_line=line_no, kind="action", text=unbold[1:].strip(), raw=unbold)
            )
            continue

        # Bare VO/OS speaker check (`林昭 VO：...`)
        m_bare = RE_BARE_CHANNEL_SPEAKER.match(unbold)
        if m_bare:
            if not is_reference:
                parsed.issues.append({
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": (
                        f"声音通道 `{m_bare.group(2)}` 未加括号，下游会误解析为角色名，"
                        f"应写为 `{m_bare.group(1)}（{m_bare.group(2).upper()}）：...`"
                    ),
                })
            current_scene.lines.append(
                LineEntry(
                    raw_line=line_no,
                    kind="dialogue",
                    speaker=m_bare.group(1).strip(),
                    channel=m_bare.group(2).upper(),
                    text=unbold.split("：", 1)[-1].split(":", 1)[-1].strip(),
                    raw=unbold,
                )
            )
            continue

        # Dialogue line
        m_sp = RE_SPEAKER_LINE.match(unbold)
        if m_sp:
            speaker = m_sp.group(1).strip()
            paren = (m_sp.group(2) or "").strip()
            body = strip_markdown_bold(m_sp.group(4).strip()) if is_reference else m_sp.group(4).strip()

            if not is_reference and speaker in INVALID_SPEAKER_NAMES:
                parsed.issues.append({
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": f"非法说话人 `{speaker}：`（必须使用具体角色名，不能把栏目名或通用标签当说话人）",
                })

            channel = ""
            if re.search(r"\b(?:VO|V\.O\.)\b|画外音", paren, re.IGNORECASE):
                channel = "VO"
            elif re.search(r"\b(?:OS|O\.S\.)\b|内心|独白|心声", paren, re.IGNORECASE):
                channel = "OS"

            current_scene.lines.append(
                LineEntry(
                    raw_line=line_no,
                    kind="dialogue",
                    speaker=speaker,
                    channel=channel,
                    text=body,
                    raw=unbold,
                )
            )
            continue

        # Unmarked plain line inside a scene
        current_scene.lines.append(LineEntry(raw_line=line_no, kind="other", text=unbold, raw=unbold))

    return parsed


# ---------------------------------------------------------------------------
# Plan GATE-SPEC parser (optional lightweight anchor reader)
# ---------------------------------------------------------------------------


def parse_gate_spec(plan_path: Path) -> dict[str, list[str]]:
    """Parse optional <!-- GATE-SPEC:BEGIN --> ... <!-- GATE-SPEC:END --> block from plan."""
    spec: dict[str, list[str]] = {
        "characters": [],
        "source_entities": [],
        "retained_terms": [],
    }
    if not plan_path.exists():
        return spec
    text = plan_path.read_text(encoding="utf-8-sig")
    start_tag = "<!-- GATE-SPEC:BEGIN -->"
    end_tag = "<!-- GATE-SPEC:END -->"
    if start_tag not in text or end_tag not in text:
        return spec
    block = text.split(start_tag, 1)[1].split(end_tag, 1)[0]
    for raw_line in block.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line and "：" not in line:
            continue
        k, v = re.split(r"[:：]", line, maxsplit=1)
        key = k.strip().lower()
        if key in spec:
            items = [x.strip() for x in re.split(r"[、,，]+", v.strip()) if x.strip()]
            spec[key].extend(items)
    return spec


# ---------------------------------------------------------------------------
# Core checks: G01, G02, R01/F01, R02/F02, R03, R05
# ---------------------------------------------------------------------------


def check_g01_structure(parsed: ParsedScript) -> list[dict[str, Any]]:
    issues = list(parsed.issues)
    if not parsed.scenes:
        issues.append({
            "severity": "FAIL",
            "code": "G01",
            "line": 1,
            "message": "未识别到任何标准场头（格式应为 `1-1 日 外 地点` 或 `第001场 日 外 地点`）。",
        })
        return issues

    for sc in parsed.scenes:
        if not sc.characters_raw:
            issues.append({
                "severity": "FAIL",
                "code": "G01",
                "line": sc.raw_line,
                "message": f"场次 `{sc.header}` 缺少 `人物：` 出场名单行。",
            })
        effective_lines = [ln for ln in sc.lines if ln.kind in ("action", "dialogue")]
        if not effective_lines:
            issues.append({
                "severity": "FAIL",
                "code": "G01",
                "line": sc.raw_line,
                "message": f"场次 `{sc.header}` 为空场（既无 `△` 画面动作行，也无人物发言行）。",
            })
    return issues


def check_g02_continuity(
    parsed: ParsedScript,
    expected_scenes: int | None,
    prev_parsed: ParsedScript | None,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    scenes = parsed.scenes
    if not scenes:
        return issues

    if expected_scenes is not None and len(scenes) != expected_scenes:
        issues.append({
            "severity": "FAIL",
            "code": "G02",
            "line": 1,
            "message": f"实测场数为 {len(scenes)} 场，与预期 `--expected-scenes {expected_scenes}` 不符。",
        })

    modes = {sc.numbering_mode for sc in scenes}
    if len(modes) > 1:
        issues.append({
            "severity": "FAIL",
            "code": "G02",
            "line": scenes[0].raw_line,
            "message": f"同一批次混用了多种场号编号体系（{', '.join(sorted(modes))}），请统一编号规范。",
        })
        return issues

    mode = next(iter(modes))
    if mode == "seq-scene":
        seen: set[int] = set()
        prev_num: int | None = None
        for sc in scenes:
            if sc.scene_num is None:
                continue
            if sc.scene_num in seen:
                issues.append({
                    "severity": "FAIL",
                    "code": "G02",
                    "line": sc.raw_line,
                    "message": f"场号重复：`第{sc.scene_num}场` 多次出现。",
                })
            elif prev_num is not None and sc.scene_num != prev_num + 1:
                issues.append({
                    "severity": "FAIL",
                    "code": "G02",
                    "line": sc.raw_line,
                    "message": f"场号不连续：上一场为 `第{prev_num}场`，当前为 `第{sc.scene_num}场`。",
                })
            seen.add(sc.scene_num)
            prev_num = sc.scene_num

        if prev_parsed and prev_parsed.scenes and prev_parsed.scenes[-1].scene_num is not None:
            last_prev = prev_parsed.scenes[-1].scene_num
            first_cur = scenes[0].scene_num
            if first_cur is not None and first_cur != last_prev + 1:
                issues.append({
                    "severity": "FAIL",
                    "code": "G02",
                    "line": scenes[0].raw_line,
                    "message": f"跨批场号未衔接：上一批末场为 `第{last_prev}场`，本批首场为 `第{first_cur}场`。",
                })

    elif mode == "ep-scene":
        seen_pairs: set[tuple[int, int]] = set()
        prev_ep: int | None = None
        prev_sc: int | None = None

        for sc in scenes:
            if sc.ep_num is None or sc.scene_num is None:
                continue
            if sc.ep_header_num is not None and sc.ep_header_num != sc.ep_num:
                issues.append({
                    "severity": "FAIL",
                    "code": "G02",
                    "line": sc.raw_line,
                    "message": f"场号 `{sc.ep_num}-{sc.scene_num}` 与所属集头 `第{sc.ep_header_num}集` 不一致。",
                })
            pair = (sc.ep_num, sc.scene_num)
            if pair in seen_pairs:
                issues.append({
                    "severity": "FAIL",
                    "code": "G02",
                    "line": sc.raw_line,
                    "message": f"场号重复：`{sc.ep_num}-{sc.scene_num}` 多次出现。",
                })
            elif prev_ep is not None and prev_sc is not None:
                if sc.ep_num == prev_ep:
                    if sc.scene_num != prev_sc + 1:
                        issues.append({
                            "severity": "FAIL",
                            "code": "G02",
                            "line": sc.raw_line,
                            "message": f"集内场号不连续：`{prev_ep}-{prev_sc}` 后紧接 `{sc.ep_num}-{sc.scene_num}`。",
                        })
                elif sc.ep_num == prev_ep + 1:
                    if sc.scene_num != 1:
                        issues.append({
                            "severity": "FAIL",
                            "code": "G02",
                            "line": sc.raw_line,
                            "message": f"新集首场未从 1 开始：`第{sc.ep_num}集` 首场为 `{sc.ep_num}-{sc.scene_num}`。",
                        })
                else:
                    issues.append({
                        "severity": "FAIL",
                        "code": "G02",
                        "line": sc.raw_line,
                        "message": f"集号跳号或倒序：`第{prev_ep}集` 后出现 `第{sc.ep_num}集`。",
                    })
            seen_pairs.add(pair)
            prev_ep, prev_sc = sc.ep_num, sc.scene_num

        if prev_parsed and prev_parsed.scenes:
            last_sc = prev_parsed.scenes[-1]
            first_sc = scenes[0]
            if (
                last_sc.ep_num is not None
                and last_sc.scene_num is not None
                and first_sc.ep_num is not None
                and first_sc.scene_num is not None
            ):
                same_ep_ok = first_sc.ep_num == last_sc.ep_num and first_sc.scene_num == last_sc.scene_num + 1
                next_ep_ok = first_sc.ep_num == last_sc.ep_num + 1 and first_sc.scene_num == 1
                if not (same_ep_ok or next_ep_ok):
                    issues.append({
                        "severity": "FAIL",
                        "code": "G02",
                        "line": first_sc.raw_line,
                        "message": (
                            f"跨批编号未衔接：上一批末场为 `{last_sc.ep_num}-{last_sc.scene_num}`，"
                            f"本批首场为 `{first_sc.ep_num}-{first_sc.scene_num}`。"
                        ),
                    })

    return issues


def extract_named_entities_from_ref(ref_parsed: ParsedScript) -> set[str]:
    """Auto-extract named characters from reference `人物：` lines, excluding generic role titles."""
    entities: set[str] = set()
    for sc in ref_parsed.scenes:
        for name in sc.characters:
            if name in GENERIC_ROLE_TITLES:
                continue
            # Only keep specific named characters (2-4 CJK chars, skip generic suffixes like 某/甲/乙)
            if 2 <= len(name) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", name):
                if not re.search(r"(?:甲|乙|丙|丁|若干|众人|群众|人员|保安|保镖|司机|经理|老板|医生|护士|律师|记者|警察|侍卫|丫鬟|官差|小二|掌柜|大爷|大妈|阿姨|大叔|老师|同学|同事|邻居|村民|股东|秘书|助理)$", name):
                    entities.add(name)
    return entities


def longest_common_substring(a: str, b: str, min_len: int = 12) -> str:
    """Exact longest common contiguous substring (fast enough for script lines)."""
    if not a or not b or len(a) < min_len or len(b) < min_len:
        return ""
    step = max(4, min_len // 2)
    if not any(a[i : i + step] in b for i in range(0, len(a) - step + 1, step)):
        return ""

    best_len = 0
    best_end = 0
    prev = [0] * (len(b) + 1)
    for i, ch_a in enumerate(a, 1):
        curr = [0] * (len(b) + 1)
        for j, ch_b in enumerate(b, 1):
            if ch_a == ch_b:
                val = prev[j - 1] + 1
                curr[j] = val
                if val > best_len:
                    best_len = val
                    best_end = i
        prev = curr
    return a[best_end - best_len : best_end]


def desensitize_line(text: str, names: set[str]) -> str:
    s = RE_INLINE_PAREN.sub("", text)
    for nm in sorted(names, key=len, reverse=True):
        if len(nm) >= 2:
            s = s.replace(nm, "<C>")
    s = RE_NUMBER_TOKEN.sub("<N>", s)
    # Keep placeholders distinct while normalizing Chinese text
    s = s.replace("<C>", "＠").replace("<N>", "＃")
    s = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9＠＃]+", "", s)
    return s


def structural_similarity(a: str, b: str) -> float:
    if len(a) < 8 or len(b) < 8:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def check_reference_gates(
    parsed: ParsedScript,
    ref_docs: list[ParsedScript],
    spec: dict[str, list[str]],
    retained_terms: set[str],
) -> list[dict[str, Any]]:
    """Run R01/F01 (entity leak), R02/F02 (literal copy), and R03 (desensitized wash-copy radar)."""
    issues: list[dict[str, Any]] = []
    if not ref_docs and not spec.get("source_entities"):
        return issues

    is_fusion = len(ref_docs) >= 2
    code_entity = "F01" if is_fusion else "R01"
    code_copy = "F02" if is_fusion else "R02"

    target_names = set(spec.get("characters", []))
    for sc in parsed.scenes:
        target_names.update(sc.characters)

    # 1. R01 / F01: Reference entity leak detection
    entity_sources: dict[str, str] = {}
    for ent in spec.get("source_entities", []):
        if ent and ent not in retained_terms and ent not in target_names:
            entity_sources[ent] = "创作方案 source_entities"

    all_ref_names: set[str] = set()
    for rdoc in ref_docs:
        rlabel = Path(rdoc.path).name
        rnames = extract_named_entities_from_ref(rdoc)
        all_ref_names.update(rnames)
        for ent in rnames:
            if ent not in retained_terms and ent not in target_names and ent not in entity_sources:
                entity_sources[ent] = rlabel

    # Scan target script lines & character lists for leaked reference entities
    if entity_sources:
        sorted_entities = sorted(entity_sources.keys(), key=len, reverse=True)
        for sc in parsed.scenes:
            check_targets: list[tuple[int, str]] = [(sc.raw_line, f"{sc.header} {sc.characters_raw}")]
            for ln in sc.lines:
                check_targets.append((ln.raw_line, ln.raw))
            for ln_no, txt in check_targets:
                for ent in sorted_entities:
                    if ent in txt:
                        # Skip if entity is substring of a valid target character or retained term present here
                        if any(ent in allowed and allowed in txt for allowed in (target_names | retained_terms)):
                            continue
                        issues.append({
                            "severity": "FAIL",
                            "code": code_entity,
                            "line": ln_no,
                            "message": (
                                f"疑似泄漏参考剧专名/原人名「{ent}」（来源：{entity_sources[ent]}）；"
                                "若为用户明确保留项，请通过 `--retain` 或方案 `retained_terms` 登记豁免。"
                            ),
                        })

    # 2. R02/F02 (literal copy >=10 chars) + R03 (desensitized wash-copy radar, WARN)
    if not ref_docs:
        return issues

    ref_pool: list[tuple[str, int, str, str, str]] = []  # (label, raw_line, raw_text, norm_text, desens_text)
    for rdoc in ref_docs:
        rlabel = Path(rdoc.path).name
        rnames = extract_named_entities_from_ref(rdoc) | set(spec.get("source_entities", []))
        for sc in rdoc.scenes:
            for ln in sc.lines:
                if ln.kind not in ("action", "dialogue"):
                    continue
                body = RE_INLINE_PAREN.sub("", ln.text)
                norm = clean_norm(body)
                if len(norm) < 10:
                    continue
                desens = desensitize_line(body, rnames)
                ref_pool.append((rlabel, ln.raw_line, ln.raw, norm, desens))

    if not ref_pool:
        return issues

    for sc in parsed.scenes:
        for ln in sc.lines:
            if ln.kind not in ("action", "dialogue"):
                continue
            body = RE_INLINE_PAREN.sub("", ln.text)
            norm = clean_norm(body)
            if len(norm) < 10:
                continue
            if any(clean_norm(rt) and clean_norm(rt) in norm for rt in retained_terms):
                continue

            desens_t = desensitize_line(body, target_names)
            hit_literal = False
            best_warn: tuple[float, str, int, str] | None = None

            for rlabel, rline, rraw, rnorm, rdesens in ref_pool:
                lcs = longest_common_substring(norm, rnorm, min_len=12)
                if len(lcs) >= 12:
                    # Skip boilerplate phrases
                    if any(lcs in bp or bp in lcs for bp in BOILERPLATE_PHRASES):
                        continue
                    issues.append({
                        "severity": "FAIL",
                        "code": code_copy,
                        "line": ln.raw_line,
                        "message": (
                            f"与参考 `{rlabel}` 第 {rline} 行存在连续 {len(lcs)} 字原句重合「{lcs}」；"
                            "请按本剧人物与处境原创改写（用户指定保留项可加 `--retain`）。"
                        ),
                    })
                    hit_literal = True
                    break

                if len(desens_t) >= 12 and len(rdesens) >= 12:
                    sim = structural_similarity(desens_t, rdesens)
                    if sim >= 0.60 and (best_warn is None or sim > best_warn[0]):
                        best_warn = (sim, rlabel, rline, rraw)

            if not hit_literal and best_warn is not None:
                sim, rlabel, rline, rraw = best_warn
                issues.append({
                    "severity": "WARN",
                    "code": "R03",
                    "line": ln.raw_line,
                    "message": (
                        f"脱敏句式相似度 {sim:.2f}（对照 `{rlabel}` 第 {rline} 行：`{rraw[:36]}`）——"
                        "疑似换皮洗稿或句式直译，请核查是否已合理化转译（合理巧合可保留并说明）。"
                    ),
                })

    return issues


# ---------------------------------------------------------------------------
# Dialogue cadence & anti-packing radars (D01 / R04 · WARN only, never FAIL)
# ---------------------------------------------------------------------------


def clean_spoken_length(text: str) -> int:
    """Measure spoken char count after stripping inline stage cues and whitespace."""
    no_paren = RE_INLINE_PAREN.sub("", text)
    return len(re.sub(r"\s+", "", no_paren))


def compute_cadence_metrics(docs: list[ParsedScript]) -> dict[str, Any]:
    spoken_lens: list[int] = []
    os_lens: list[int] = []
    action_lens: list[int] = []
    for doc in docs:
        for sc in doc.scenes:
            for ln in sc.lines:
                if ln.kind == "action":
                    al = len(re.sub(r"\s+", "", ln.text))
                    if al > 0:
                        action_lens.append(al)
                elif ln.kind == "dialogue":
                    dl = clean_spoken_length(ln.text)
                    if dl <= 0:
                        continue
                    if ln.channel == "OS":
                        os_lens.append(dl)
                    else:
                        spoken_lens.append(dl)

    def _stats(vals: list[int]) -> dict[str, Any]:
        if not vals:
            return {"count": 0, "avg": 0.0, "p50": 0, "p90": 0, "le15_pct": 0.0, "ge60_pct": 0.0, "ge85_pct": 0.0}
        sv = sorted(vals)
        n = len(sv)
        return {
            "count": n,
            "avg": round(sum(sv) / n, 1),
            "p50": sv[int(n * 0.50)],
            "p90": sv[min(n - 1, int(n * 0.90))],
            "le15_pct": round(sum(1 for x in sv if x <= 15) * 100.0 / n, 1),
            "ge60_pct": round(sum(1 for x in sv if x >= 60) * 100.0 / n, 1),
            "ge85_pct": round(sum(1 for x in sv if x >= 85) * 100.0 / n, 1),
        }

    sp = _stats(spoken_lens)
    os_s = _stats(os_lens)
    ac_avg = round(sum(action_lens) / len(action_lens), 1) if action_lens else 0.0
    return {
        "spoken": sp,
        "os": {"count": os_s["count"], "avg": os_s["avg"]},
        "action_avg": ac_avg,
        "action_count": len(action_lens),
    }


def check_dialogue_cadence(
    parsed: ParsedScript,
    ref_docs: list[ParsedScript],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """D01 (anti-monologue-packing), D02 (action-line packing), & R04 (reference-anchored cadence drift). WARN only."""
    issues: list[dict[str, Any]] = []
    target_m = compute_cadence_metrics([parsed])
    ref_m = compute_cadence_metrics(ref_docs) if ref_docs else None

    # D01a, D01b & D02a: per-line extreme monologue, consecutive heavy-monologue, and bloated action line check
    for sc in parsed.scenes:
        prev_spoken_heavy: tuple[int, int] | None = None  # (line_no, char_len)
        for ln in sc.lines:
            if ln.kind == "action":
                al = len(re.sub(r"\s+", "", ln.text))
                if al >= 120:
                    issues.append({
                        "severity": "WARN",
                        "code": "D02",
                        "line": ln.raw_line,
                        "message": (
                            f"`△` 画面动作行达 {al} 字（≥120字），疑似把多镜连续动作或小说化背景解释塞入单行；"
                            "若非必需的复杂机械/生图视觉特写，建议按『一镜一动』拆成清晰短拍点。"
                        ),
                    })
                continue
            if ln.kind != "dialogue":
                continue
            dl = clean_spoken_length(ln.text)
            if dl <= 0:
                continue
            if ln.channel == "OS":
                prev_spoken_heavy = None
                if dl >= 110:
                    issues.append({
                        "severity": "WARN",
                        "code": "D01",
                        "line": ln.raw_line,
                        "message": (
                            f"`{ln.speaker}（OS）` 内心独白达 {dl} 字（≥110字），疑似过度打包复述；"
                            "若属独自算账/复盘特种长段可注明保留，否则建议精简或拆分。"
                        ),
                    })
            else:
                if dl >= 85:
                    issues.append({
                        "severity": "WARN",
                        "code": "D01",
                        "line": ln.raw_line,
                        "message": (
                            f"`{ln.speaker}` 单句口播达 {dl} 字（≥85字），疑似单人打包念报告；"
                            "按案例手法若非配角抛险/反派甩锅/情绪爆发特种长句，建议靠对手追问、质疑或打断拆成短句回合。"
                        ),
                    })
                if dl >= 65:
                    if prev_spoken_heavy is not None:
                        issues.append({
                            "severity": "WARN",
                            "code": "D01",
                            "line": ln.raw_line,
                            "message": (
                                f"同场连续两句口播均 ≥65 字（第 {prev_spoken_heavy[0]} 行 {prev_spoken_heavy[1]} 字 → "
                                f"本行 {dl} 字），疑似连续宣讲；建议在两段间插入追问、反咬或动作消化拆开回合。"
                            ),
                        })
                    prev_spoken_heavy = (ln.raw_line, dl)
                else:
                    prev_spoken_heavy = None

    sp = target_m["spoken"]
    # R04: Reference-anchored cadence drift (requires sufficient samples on both sides)
    if ref_m and ref_m["spoken"]["count"] >= 10 and sp["count"] >= 10:
        rsp = ref_m["spoken"]
        drifts: list[str] = []
        if sp["avg"] > rsp["avg"] * 1.45 and sp["avg"] > 34.0:
            drifts.append(f"口播均字 {sp['avg']} > 参考 {rsp['avg']}×1.45")
        if (rsp["le15_pct"] - sp["le15_pct"]) >= 15.0 and sp["le15_pct"] < 25.0:
            drifts.append(f"≤15字短句占比仅 {sp['le15_pct']}%（参考 {rsp['le15_pct']}%）")
        if (sp["ge60_pct"] - rsp["ge60_pct"]) >= 12.0 and sp["ge60_pct"] >= 18.0:
            drifts.append(f"≥60字长句占比达 {sp['ge60_pct']}%（参考 {rsp['ge60_pct']}%）")
        if (
            ref_m.get("action_count", 0) >= 10
            and target_m.get("action_count", 0) >= 10
            and ref_m["action_avg"] > 0
            and target_m["action_avg"] > ref_m["action_avg"] * 2.1
            and target_m["action_avg"] > 52.0
        ):
            drifts.append(f"△动作行均字 {target_m['action_avg']} > 参考 {ref_m['action_avg']}×2.1")
        if drifts:
            issues.append({
                "severity": "WARN",
                "code": "R04",
                "line": 0,
                "message": (
                    f"动作/对白节奏相对参考原场明显偏胖（{'；'.join(drifts)}）——"
                    "请回查是否丢掉了参考原场的短切表现手法（事实与逻辑不减，拆回短句交锋与一镜一动即可）。"
                ),
            })
    elif (not ref_m or ref_m["spoken"]["count"] < 10) and sp["count"] >= 15:
        # D01c fallback batch cadence check when no reference is supplied
        batch_flags: list[str] = []
        if sp["avg"] > 40.0:
            batch_flags.append(f"口播均字 {sp['avg']} > 40")
        if sp["le15_pct"] < 20.0:
            batch_flags.append(f"≤15字短句占比仅 {sp['le15_pct']}%（<20%）")
        if batch_flags:
            issues.append({
                "severity": "WARN",
                "code": "D01",
                "line": 0,
                "message": (
                    f"本批整体对白偏长（{'；'.join(batch_flags)}），建议复核是否缺少短促快刀句与来回拆段。"
                ),
            })

    if target_m.get("action_count", 0) >= 10 and target_m["action_avg"] > 60.0:
        issues.append({
            "severity": "WARN",
            "code": "D02",
            "line": 0,
            "message": f"本批 `△` 画面动作行整体偏臃肿（均字 {target_m['action_avg']} > 60），建议按一镜一动拆分多镜堆砌段落。",
        })

    cadence_meta: dict[str, Any] = {"target": target_m}
    if ref_m and ref_m["spoken"]["count"] > 0:
        cadence_meta["reference"] = ref_m
    return issues, cadence_meta


def check_mapping_file(
    mapping_path: Path,
    ref_docs: list[ParsedScript],
    spec: dict[str, list[str]],
    retained_terms: set[str],
) -> list[dict[str, Any]]:
    """R05: Check that 写作对应 exists, has core columns, and post-write landing is filled."""
    issues: list[dict[str, Any]] = []
    if not mapping_path.exists():
        issues.append({
            "severity": "FAIL",
            "code": "R05",
            "line": 1,
            "message": f"缺少写作对应文件：`{mapping_path}`（复刻/融合须先落盘剥皮抽骨与合理化对应）。",
        })
        return issues

    text = mapping_path.read_text(encoding="utf-8-sig").strip()
    if len(text) < 40:
        issues.append({
            "severity": "FAIL",
            "code": "R05",
            "line": 1,
            "message": f"写作对应文件过短或为空：`{mapping_path}`。",
        })
        return issues

    if "合理化" not in text and "拟实现" not in text and "新事件" not in text:
        issues.append({
            "severity": "WARN",
            "code": "R05",
            "line": 1,
            "message": "写作对应文件未见「合理化设计/拟实现」栏目，请确认已完成拿过来时的本土合理化转译。",
        })

    if not any(k in text for k in ("表现手法", "动作与对白", "动作对白", "演法", "拆句", "短句", "实物")):
        issues.append({
            "severity": "WARN",
            "code": "R05",
            "line": 1,
            "message": "写作对应文件未见「原场动作与对白表现手法（筋）」提取与落法记录，建议按『骨同·筋同·肉异』补明实物替台词与短句拆回合手法。",
        })

    if "写后" not in text and "实际落点" not in text and "纠偏" not in text:
        issues.append({
            "severity": "WARN",
            "code": "R05",
            "line": 1,
            "message": "写作对应文件未见「写后实际落点/纠偏」回填记录。",
        })

    # If markdown table has a skeleton column, gently warn if reference character names remain inside it
    ref_names: set[str] = set(spec.get("source_entities", []))
    for rdoc in ref_docs:
        ref_names.update(extract_named_entities_from_ref(rdoc))
    ref_names -= retained_terms
    ref_names -= set(spec.get("characters", []))

    if ref_names:
        skeleton_col_idx: int | None = None
        for idx, raw_line in enumerate(text.splitlines(), 1):
            s = raw_line.strip()
            if not s.startswith("|"):
                continue
            cols = [c.strip() for c in s.strip("|").split("|")]
            if skeleton_col_idx is None:
                for ci, col in enumerate(cols):
                    if "去壳" in col or "爆款骨架" in col:
                        skeleton_col_idx = ci
                        break
                continue
            if all(re.fullmatch(r"[-:\s]+", c or "-") for c in cols):
                continue
            if skeleton_col_idx < len(cols):
                cell = cols[skeleton_col_idx]
                leaked = [rn for rn in ref_names if rn in cell]
                if leaked:
                    issues.append({
                        "severity": "WARN",
                        "code": "R05",
                        "line": idx,
                        "message": f"写作对应「去壳骨架」栏仍残留参考剧专名：{'、'.join(sorted(leaked))}，建议用中性骨架语言抽象。",
                    })
                    break

    return issues


# ---------------------------------------------------------------------------
# Gate 3: Handoff & workspace completeness verifier
# ---------------------------------------------------------------------------


def parse_range_arg(range_str: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*0*(\d+)\s*[-－—~至]\s*0*(\d+)\s*", range_str)
    if not m:
        raise ValueError(f"无效的范围格式 `{range_str}`，应类似 `1-20` 或 `021-040`。")
    start, end = int(m.group(1)), int(m.group(2))
    if start <= 0 or end < start:
        raise ValueError(f"无效的范围起止：`{start}-{end}`。")
    return start, end


def expected_five_scene_groups(start: int, end: int) -> list[tuple[int, int]]:
    groups: list[tuple[int, int]] = []
    cur = start
    while cur <= end:
        grp_end = min(cur + 4, end)
        groups.append((cur, grp_end))
        cur = grp_end + 1
    return groups


def file_matches_range(filename: str, start: int, end: int) -> bool:
    nums = [int(n) for n in re.findall(r"\d+", filename)]
    if len(nums) >= 2:
        for i in range(len(nums) - 1):
            if nums[i] == start and nums[i + 1] == end:
                return True
    if start == end and nums and nums[-1] == start:
        return True
    return False


def find_range_file(directory: Path, start: int, end: int) -> Path | None:
    if not directory.is_dir():
        return None
    for p in sorted(directory.iterdir()):
        if p.is_file() and file_matches_range(p.name, start, end):
            return p
    return None


def verify_handoff(
    project_dir: Path,
    version: str,
    range_str: str,
    mode: str | None,
    explicit_script: Path | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    start, end = parse_range_arg(range_str)
    expected_count = end - start + 1
    meta: dict[str, Any] = {
        "project": str(project_dir),
        "version": version,
        "range": f"{start}-{end}",
        "expected_scenes": expected_count,
        "checked_files": {},
    }

    if not project_dir.is_dir():
        issues.append({
            "severity": "FAIL",
            "code": "H01",
            "line": 0,
            "message": f"创作项目目录不存在：`{project_dir}`",
        })
        return issues, meta

    # 1. Clean script file in 正文/<version>/
    script_file = explicit_script or find_range_file(project_dir / "正文" / version, start, end)
    if script_file is None or not script_file.is_file():
        issues.append({
            "severity": "FAIL",
            "code": "H01",
            "line": 0,
            "message": f"未在 `正文/{version}/` 找到覆盖 `{start}-{end}` 场的纯净正文文件。",
        })
    else:
        meta["checked_files"]["script"] = str(script_file)
        parsed = parse_script_text(script_file.read_text(encoding="utf-8-sig"), str(script_file))
        issues.extend(check_g01_structure(parsed))
        issues.extend(check_g02_continuity(parsed, expected_count, None))

    ver_docs = project_dir / "稿件资料" / version

    # 2. Check record in 稿件资料/<version>/检查记录/
    check_rec = find_range_file(ver_docs / "检查记录", start, end)
    if check_rec is None:
        issues.append({
            "severity": "FAIL",
            "code": "H02",
            "line": 0,
            "message": f"未在 `稿件资料/{version}/检查记录/` 找到对应 `{start}-{end}` 场的检查记录文件。",
        })
    else:
        meta["checked_files"]["check_record"] = str(check_rec)
        rec_text = check_rec.read_text(encoding="utf-8-sig").strip()
        if len(rec_text) < 30:
            issues.append({
                "severity": "FAIL",
                "code": "H02",
                "line": 0,
                "message": f"检查记录文件内容过空：`{check_rec}`",
            })

    # 3. Five-scene summaries in 稿件资料/<version>/五场概括/
    five_dir = ver_docs / "五场概括"
    missing_groups: list[str] = []
    found_groups: list[str] = []
    for gs, ge in expected_five_scene_groups(start, end):
        gf = find_range_file(five_dir, gs, ge)
        if gf is None:
            missing_groups.append(f"{gs:03d}-{ge:03d}")
        else:
            found_groups.append(gf.name)
    meta["checked_files"]["five_scene_summaries"] = found_groups
    if missing_groups:
        issues.append({
            "severity": "FAIL",
            "code": "H03",
            "line": 0,
            "message": f"`稿件资料/{version}/五场概括/` 缺失以下分组文件：{', '.join(missing_groups)}",
        })

    # 4. Batch handoff in 稿件资料/<version>/批次交接/
    handoff_file = find_range_file(ver_docs / "批次交接", start, end)
    if handoff_file is None:
        issues.append({
            "severity": "FAIL",
            "code": "H04",
            "line": 0,
            "message": f"未在 `稿件资料/{version}/批次交接/` 找到对应 `{start}-{end}` 场的交接文件。",
        })
    else:
        meta["checked_files"]["batch_handoff"] = str(handoff_file)

    # 5. Writing mapping (required for recreation / fusion / imitation)
    mapping_file = find_range_file(ver_docs / "写作对应", start, end)
    if mapping_file is not None:
        meta["checked_files"]["writing_mapping"] = str(mapping_file)
    elif mode in ("recreation", "fusion", "imitation"):
        issues.append({
            "severity": "FAIL",
            "code": "H05",
            "line": 0,
            "message": f"模式 `{mode}` 缺少 `稿件资料/{version}/写作对应/` 下对应 `{start}-{end}` 场的写作对应文件。",
        })

    # 6. Living canon records (including action/dialogue craft card) & project index
    for name in ("人物与核心设定.md", "当前剧情状态.md", "推进情绪与表现手法.md"):
        p = ver_docs / name
        if p.is_file() and p.read_text(encoding="utf-8-sig").strip():
            meta["checked_files"][name] = str(p)
        else:
            issues.append({
                "severity": "WARN",
                "code": "H06",
                "line": 0,
                "message": f"未见或为空：`稿件资料/{version}/{name}`（请确认活设定、剧情状态与本剧动作对白表现手法卡已就位）。",
            })

    index_file = project_dir / "项目索引.md"
    if not index_file.is_file():
        issues.append({
            "severity": "FAIL",
            "code": "H06",
            "line": 0,
            "message": f"缺少项目总导航：`{index_file}`",
        })
    else:
        meta["checked_files"]["project_index"] = str(index_file)
        idx_text = index_file.read_text(encoding="utf-8-sig")
        if version not in idx_text:
            issues.append({
                "severity": "WARN",
                "code": "H06",
                "line": 0,
                "message": f"`项目索引.md` 中未检索到版本 `{version}`，请核对是否已同步更新索引。",
            })

    return issues, meta


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------


def summarize(issues: list[dict[str, Any]]) -> dict[str, Any]:
    fail_cnt = sum(1 for x in issues if x["severity"] == "FAIL")
    warn_cnt = sum(1 for x in issues if x["severity"] == "WARN")
    overall = "FAIL" if fail_cnt > 0 else ("WARN" if warn_cnt > 0 else "PASS")
    return {"overall": overall, "fail": fail_cnt, "warn": warn_cnt}


def format_report(payload: dict[str, Any]) -> str:
    summary = payload["summary"]
    lines = [
        f"写作闸门机检结果：{summary['overall']}（FAIL {summary['fail']} / WARN {summary['warn']}）",
    ]
    if "script_stats" in payload:
        st = payload["script_stats"]
        lines.append(
            f"正文统计：{st['path']} ｜ 集头 {st['episodes']} / 场次 {st['scenes']} / "
            f"动作行 {st['action_lines']} / 对白行 {st['dialogue_lines']}"
        )
        cad = st.get("cadence")
        if cad and cad.get("target", {}).get("spoken", {}).get("count", 0) > 0:
            tsp = cad["target"]["spoken"]
            tos = cad["target"]["os"]
            tac = cad["target"]["action_avg"]
            os_part = f" ｜ OS均 {tos['avg']} 字({tos['count']}行)" if tos["count"] else ""
            lines.append(
                f"对白节奏画像：口播均 {tsp['avg']} 字（P50={tsp['p50']} / ≤15字 {tsp['le15_pct']}% / "
                f"≥60字 {tsp['ge60_pct']}%）{os_part} ｜ △均 {tac} 字"
            )
            if "reference" in cad:
                rsp = cad["reference"]["spoken"]
                lines.append(
                    f"参考节奏对照：参考原场口播均 {rsp['avg']} 字（P50={rsp['p50']} / "
                    f"≤15字 {rsp['le15_pct']}% / ≥60字 {rsp['ge60_pct']}%）"
                )
    if "handoff" in payload:
        hf = payload["handoff"]
        lines.append(
            f"落盘核销：{hf['project']} ｜ 版本 {hf['version']} ｜ 范围 {hf['range']} 场"
        )
    if not payload["issues"]:
        lines.append("[PASS] 全部客观硬底线通过。")
    else:
        lines.append("")
        for item in payload["issues"]:
            loc = f"第 {item['line']} 行 " if item.get("line") else ""
            lines.append(f"- [{item['severity']}][{item['code']}] {loc}{item['message']}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Built-in self-test suite
# ---------------------------------------------------------------------------


def run_self_test() -> int:
    results: list[tuple[str, bool, str]] = []

    def assert_case(name: str, cond: bool, detail: str = "") -> None:
        results.append((name, cond, detail))

    good_script = """第1集
1-1 夜 外 镇西·铮诚汽修院
人物：沈铮、货车司机
△一辆货车停在院门口，双闪照着门槛。货车打火两下，发动机没起来。
△手机屏幕弹出消息：“今晚十二点前不到鱼市就扣尾款”。
△沈铮“啪”地拍了一下车门，快步走出来。
沈铮（摆手）：先别打了，我来看看。
货车司机（急得冒汗）：师傅，这车拉了一车活鱼，再不走全得闷死！
沈铮（OS）：听这动静，八成是起动机碳刷卡死了。
沈铮：熄火，把引擎盖拉开。（蹲身抽出扳手）十分钟给你弄好。

1-2 夜 内 维修棚
人物：沈铮、货车司机、陈老三（VO）
△沈铮拧下碳刷盖，把烧黑的零件抖在手里。
陈老三（VO）：沈铮，明早八点以前把院子腾空，别逼我带人来砸。
沈铮（冷笑）：告诉他，想拆我这院子，先问问手里这把扳手答不答应。
"""
    p_good = parse_script_text(good_script, "good.txt")
    i_good = check_g01_structure(p_good) + check_g02_continuity(p_good, 2, None)
    assert_case("1. 标准纯净正文（含屏幕文字+拟声词+OS+VO）应全绿", not i_good, str(i_good))

    bad_format = """第1集
1-1 夜 外 院子
△沈铮喊道：“先别打了，给我站住！”
林昭 VO：门外传来脚步声。
人物：这句把栏目名当说话人了。
> [机制|冲突] 不该混进纯净正文的批注
"""
    p_bad = parse_script_text(bad_format, "bad.txt")
    i_bad = check_g01_structure(p_bad)
    codes_bad = [x["code"] for x in i_bad]
    assert_case(
        "2. 缺人物行 + △混台词 + 裸VO + 非法说话人 + 批注污染应全部拦截 G01",
        len(i_bad) >= 5 and all(c == "G01" for c in codes_bad),
        str(i_bad),
    )

    bad_cont = """第1集
1-1 日 内 厅堂
人物：林昭
△林昭推门进来。

1-3 日 内 厅堂
人物：林昭
△林昭坐下。
"""
    p_bc = parse_script_text(bad_cont, "bad_cont.txt")
    i_bc = check_g02_continuity(p_bc, 2, None)
    assert_case("3. 集内跳号 1-1 -> 1-3 应拦截 G02", any(x["code"] == "G02" for x in i_bc), str(i_bc))

    # Cross-batch continuity test
    prev_seq = parse_script_text("第020场 夜 外 门口\n人物：甲\n△甲关门。\n", "prev.txt")
    next_seq_ok = parse_script_text("第021场 夜 内 屋里\n人物：甲\n△甲点灯。\n", "next_ok.txt")
    next_seq_bad = parse_script_text("第023场 夜 内 屋里\n人物：甲\n△甲点灯。\n", "next_bad.txt")
    assert_case(
        "4. 连续单场号跨批衔接（20->21 过，20->23 拦）",
        not check_g02_continuity(next_seq_ok, 1, prev_seq)
        and any(x["code"] == "G02" for x in check_g02_continuity(next_seq_bad, 1, prev_seq)),
    )

    # Recreation & fusion reference tests (R01, R02, R03, retained exemption, F01/F02)
    ref_a = """## 第1集【1min30s】
### 1-1 夜 内 宴会厅
人物：陆景琛、苏晚、保安
> [场功能] 开场当众退婚施压
△陆景琛把那张沾着红酒印的支票狠狠甩在苏晚脸上，冷冷盯着周围宾客。
陆景琛：苏晚，你拿着这五十万滚出京城，以后别再纠缠陆家半步。
"""
    ref_b = """第1集
1-1 日 外 当铺门口
人物：顾寒舟、许清瑶
△顾寒舟一把掀翻木桌，铁算盘砸在青石板上四分五裂。
顾寒舟：账册里的三笔亏空，今天不交代清楚谁也别想迈出大门！
"""
    recreation_leak_copy = """第1集
1-1 夜 内 侯府正堂
人物：谢凛、林昭
△陆景琛的旧名字漏进来了，谢凛站起身。
谢凛：林昭，你拿着这五十万滚出京城，以后别再纠缠陆家半步。
"""
    recreation_wash = """第1集
1-1 夜 内 侯府正堂
人物：谢凛、林昭
△谢凛把那张沾着茶水印的银票重重丢在林昭面前的桌上，冷眼扫向满堂宾客。
谢凛：林昭，你拿着这三百两滚出燕京，以后别再纠缠谢府半步。
"""
    recreation_clean = """第1集
1-1 夜 内 侯府正堂
人物：谢凛、林昭
△谢凛抬脚踩住案上的庚帖，火折子一偏，纸角立刻窜起青烟。
谢凛：这门亲事到此为止，林姑娘趁天黑出府，免得明日满城看笑话。
"""
    p_ref_a = parse_script_text(ref_a, "ref_a.md", is_reference=True)
    p_ref_b = parse_script_text(ref_b, "ref_b.txt", is_reference=True)

    i_leak = check_reference_gates(parse_script_text(recreation_leak_copy, "t1.txt"), [p_ref_a], {}, set())
    assert_case(
        "5. 复刻参考人名泄漏(R01) + 原句照抄(R02) 均应拦截",
        any(x["code"] == "R01" for x in i_leak) and any(x["code"] == "R02" for x in i_leak),
        str(i_leak),
    )

    i_wash = check_reference_gates(parse_script_text(recreation_wash, "t2.txt"), [p_ref_a], {}, set())
    assert_case(
        "6. 复刻换皮洗稿应触发 R03 脱敏预警(WARN)且不误报 R01",
        any(x["code"] == "R03" and x["severity"] == "WARN" for x in i_wash)
        and not any(x["code"] == "R01" for x in i_wash),
        str(i_wash),
    )

    i_clean = check_reference_gates(parse_script_text(recreation_clean, "t3.txt"), [p_ref_a], {}, set())
    assert_case("7. 合理化原创复刻稿应 0 FAIL / 0 WARN", not i_clean, str(i_clean))

    # Retained term exemption test
    i_retain = check_reference_gates(
        parse_script_text(recreation_leak_copy, "t1.txt"),
        [p_ref_a],
        {},
        {"陆景琛", "拿着这五十万滚出京城"},
    )
    assert_case("8. 用户指定保留项 `--retain` 应正确豁免", not i_retain, str(i_retain))

    # Multi-source fusion F01/F02 test
    fusion_bad = """第1集
1-1 夜 内 侯府正堂
人物：谢凛、林昭
△顾寒舟这个乙剧人名漏进来了。
谢凛：账册里的三笔亏空，今天不交代清楚谁也别想迈出大门！
"""
    i_fus = check_reference_gates(parse_script_text(fusion_bad, "f.txt"), [p_ref_a, p_ref_b], {}, set())
    assert_case(
        "9. 多剧融合(>=2参考)自动升级为 F01/F02 联合拦截",
        any(x["code"] == "F01" for x in i_fus) and any(x["code"] == "F02" for x in i_fus),
        str(i_fus),
    )

    # Gate 3 verify-handoff test in temp directory
    with tempfile.TemporaryDirectory() as td:
        proj = Path(td) / "新剧"
        (proj / "正文" / "v1").mkdir(parents=True)
        (proj / "稿件资料" / "v1" / "检查记录").mkdir(parents=True)
        (proj / "稿件资料" / "v1" / "五场概括").mkdir(parents=True)
        (proj / "稿件资料" / "v1" / "批次交接").mkdir(parents=True)
        (proj / "稿件资料" / "v1" / "写作对应").mkdir(parents=True)
        (proj / "正文" / "v1" / "第001-002场.txt").write_text(good_script, encoding="utf-8")
        (proj / "稿件资料" / "v1" / "检查记录" / "第001-002场.md").write_text(
            "# 检查记录\n- 机检 PASS\n- 三层合理化核查通过，保骨换肉成立。\n", encoding="utf-8"
        )
        (proj / "稿件资料" / "v1" / "五场概括" / "第001-002场.md").write_text("# 五场概括\n", encoding="utf-8")
        (proj / "稿件资料" / "v1" / "批次交接" / "第001-002场.md").write_text("# 交接\n", encoding="utf-8")
        (proj / "稿件资料" / "v1" / "写作对应" / "第001-002场.md").write_text(
            "| 目标 | 去壳骨架 | 原场表现手法 | 合理化设计 | 写后实际落点 |\n"
            "|---|---|---|---|---|\n"
            "| 1-1 | 施压 | 实物动作替台词+短句顶牛 | 新事件 | 已落实 |\n",
            encoding="utf-8",
        )
        (proj / "稿件资料" / "v1" / "人物与核心设定.md").write_text("# 人物\n沈铮\n", encoding="utf-8")
        (proj / "稿件资料" / "v1" / "当前剧情状态.md").write_text("# 状态\n", encoding="utf-8")
        (proj / "稿件资料" / "v1" / "推进情绪与表现手法.md").write_text("# 动作与对白表现手法卡\n", encoding="utf-8")
        (proj / "项目索引.md").write_text("# 项目索引\n当前版本：v1\n", encoding="utf-8")

        h_issues, _ = verify_handoff(proj, "v1", "1-2", "recreation", None)
        assert_case("10. Gate 3 落盘齐备核销（完整项目）应 PASS", not h_issues, str(h_issues))

        # Remove 推进情绪与表现手法.md and verify H06 WARN
        (proj / "稿件资料" / "v1" / "推进情绪与表现手法.md").unlink()
        h_craft_miss, _ = verify_handoff(proj, "v1", "1-2", "recreation", None)
        assert_case(
            "10b. Gate 3 缺失推进情绪与表现手法卡应触发 H06 WARN",
            any(x["code"] == "H06" and x["severity"] == "WARN" for x in h_craft_miss),
            str(h_craft_miss),
        )
        (proj / "稿件资料" / "v1" / "推进情绪与表现手法.md").write_text("# 动作与对白表现手法卡\n", encoding="utf-8")

        # Remove check record and verify H02 FAIL
        (proj / "稿件资料" / "v1" / "检查记录" / "第001-002场.md").unlink()
        h_miss, _ = verify_handoff(proj, "v1", "1-2", "recreation", None)
        assert_case(
            "11. Gate 3 缺失检查记录应拦截 H02",
            any(x["code"] == "H02" and x["severity"] == "FAIL" for x in h_miss),
            str(h_miss),
        )

        # R05 mapping check (leaked ref name in skeleton column -> WARN)
        bad_map = proj / "稿件资料" / "v1" / "写作对应" / "第001-002场.md"
        bad_map.write_text(
            "| 目标场次 | 去壳爆款骨架 | 按新大纲合理化设计 | 写后实际落点 |\n"
            "| --- | --- | --- | --- |\n"
            "| 1-1 | 陆景琛当众退婚施压 | 谢凛火烧庚帖逼林昭离府 | 已落实 |\n",
            encoding="utf-8",
        )
        r5_issues = check_mapping_file(bad_map, [p_ref_a], {}, set())
        assert_case(
            "12. R05 写作对应「去壳骨架」栏残留参考原人名且缺表现手法栏应触发 WARN",
            sum(1 for x in r5_issues if x["code"] == "R05" and x["severity"] == "WARN") >= 2,
            str(r5_issues),
        )

    # Dialogue cadence tests (D01 / R04)
    fast_ref_text = "\n".join([
        "## 第1集【1min00s】",
        "### 1-1 日 内 车间",
        "人物：甲、乙",
        "甲：停手！",
        "乙：凭什么？",
        "甲：这批料不对。",
        "乙：胡说，我刚验过。",
        "甲：你翻过来看背面。",
        "乙：这怎么有裂口？",
        "甲：刚砸出来的。",
        "乙：谁干的？",
        "甲：去问二组。",
        "乙：好，我这就查。",
        "甲：快点。",
        "乙：放心。",
    ])
    fast_target_text = "\n".join([
        "第1集",
        "1-1 日 外 铁棚",
        "人物：丙、丁",
        "丙：别动！",
        "丁：干嘛？",
        "丙：这块钢有问题。",
        "丁：刚才秤都过了。",
        "丙：你擦掉油泥看看。",
        "丁：断口发白？",
        "丙：今早刚砸的。",
        "丁：谁这么大胆？",
        "丙：查工具箱就知道。",
        "丁：我马上去拿锤。",
        "丙：快。",
        "丁：好。",
    ])
    p_fast_ref = parse_script_text(fast_ref_text, "fast_ref.md", is_reference=True)
    p_fast_tgt = parse_script_text(fast_target_text, "fast_tgt.txt")
    i_cad_ok, _ = check_dialogue_cadence(p_fast_tgt, [p_fast_ref])
    assert_case("13. 对齐参考快切短句节奏应 0 D01 / 0 R04 WARN", not i_cad_ok, str(i_cad_ok))

    heavy_lines = [
        "第1集",
        "1-1 日 外 铁棚",
        "人物：丙、丁",
    ]
    long_a = "第一，我不是替他求情，我是替全棚算清这笔二十贝点的明账，打折他胳膊今晚过不了铁秤白白亏掉整副好钢，不如留他在棚里天天分拣抵债，以后拆出好钢都按公账码齐，再敢动手脚我自己送他上木筏！"
    long_b = "第二，你这把滑轮铁弓虽然已经摸到了一级白灯天花板，但单用废机油淬火冷得太慢芯硬不够，必须先盐水急冷三息再转热机油缓冷保韧芯，后天清晨铁匠行开考正规工坊牌照，拿着这半张红章担保条去吧！"
    for idx_h in range(5):
        heavy_lines.append(f"丙：{long_a}")
        heavy_lines.append(f"丁：{long_b}")
    p_heavy = parse_script_text("\n".join(heavy_lines), "heavy.txt")
    i_cad_heavy, _ = check_dialogue_cadence(p_heavy, [p_fast_ref])
    assert_case(
        "14. 打包长报告+连续>=65字+相对短句参考漂移应同时触发 D01 与 R04（仅 WARN 无 FAIL）",
        any(x["code"] == "D01" and x["severity"] == "WARN" for x in i_cad_heavy)
        and any(x["code"] == "R04" and x["severity"] == "WARN" for x in i_cad_heavy)
        and not any(x["severity"] == "FAIL" for x in i_cad_heavy),
        str(i_cad_heavy),
    )

    wordy_ref_lines = ["## 第1集【1min20s】", "### 1-1 日 内 厅堂", "人物：甲、乙"]
    med_line = "这笔账前后拖了整整三年，账册里每一笔进出都有印信可查，你今日若拿不出实据，休想轻易脱身离去。"
    for _ in range(10):
        wordy_ref_lines.append(f"甲：{med_line}")
    wordy_tgt_lines = ["第1集", "1-1 日 内 厅堂", "人物：丙、丁"]
    for _ in range(10):
        wordy_tgt_lines.append("丙：这桩买卖从去年腊月一直谈到今春，契约里每一条银钱交割都写得清清楚楚，今日不把尾款清了谁都别走。")
    i_wordy, _ = check_dialogue_cadence(
        parse_script_text("\n".join(wordy_tgt_lines), "wordy_tgt.txt"),
        [parse_script_text("\n".join(wordy_ref_lines), "wordy_ref.md", is_reference=True)],
    )
    assert_case(
        "15. 参考剧本身为长对白体裁时，同节奏新稿不应误报 R04",
        not any(x["code"] == "R04" for x in i_wordy),
        str(i_wordy),
    )

    os_script = "\n".join([
        "第1集",
        "1-1 夜 内 小屋",
        "人物：丙",
        "丙（OS）：现在兜里一共四十二贝点，明后两天风暴封海大铁秤还得扣十点，抢囤焦炭机油配件最多花十点，剩二十二点压底，后天黄昏交齐二十件就能收回二百点尾款，把家底翻成两百多点，这笔账稳赚不赔。",
    ])
    i_os, _ = check_dialogue_cadence(parse_script_text(os_script, "os.txt"), [])
    assert_case(
        "16. 95字以内主角算账 OS 不应误报 D01（OS 阈值放宽至 110 字）",
        not any(x["code"] == "D01" for x in i_os),
        str(i_os),
    )

    bloated_action_script = "\n".join([
        "第1集",
        "1-1 日 外 铁棚",
        "人物：丙",
        "△丙蹲在泥水坑边一言不发地盯着地上那块裂成两半的厚钢板，脑海里回想起三天前刚下船时兜里只剩三枚铜贝点的窘迫处境，紧接着又起身走到墙角翻出两把生锈大铁锤和一桶发黑废机油，慢条斯理地拧开底盖挑出里头卡死齿轮的白盐结晶再重新扣紧螺栓试摇了三圈确认顺滑无比。",
    ])
    i_d02, _ = check_dialogue_cadence(parse_script_text(bloated_action_script, "d02.txt"), [])
    assert_case(
        "17. 单条 △ 画面动作行 >=120 字塞入多镜与心理回顾应触发 D02 WARN（不硬拦 FAIL）",
        any(x["code"] == "D02" and x["severity"] == "WARN" for x in i_d02)
        and not any(x["severity"] == "FAIL" for x in i_d02),
        str(i_d02),
    )

    failed = 0
    for name, ok, detail in results:
        badge = "[PASS]" if ok else "[FAIL]"
        print(f"{badge} {name}")
        if not ok:
            failed += 1
            if detail:
                print(f"       详情: {detail}")
    print(f"\nSelf-test 汇总：{len(results) - failed}/{len(results)} 通过")
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------------------
# CLI Entry
# ---------------------------------------------------------------------------


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="微短剧/漫剧写作批次轻量机检与 Gate 3 落盘契约核销（零误伤短剧节奏）。"
    )
    parser.add_argument("script", nargs="?", help="待检纯净剧本路径（如 正文/v1/第001-020场.txt）")
    parser.add_argument("--expected-scenes", type=int, default=None, help="本批预期场数（校验 G02）")
    parser.add_argument(
        "--mode",
        choices=["recreation", "fusion", "imitation", "continuation", "adaptation"],
        default=None,
        help="写作模式（用于条件激活相应闸门）",
    )
    parser.add_argument("--prev", default=None, help="上一批正文路径（校验跨批编号连续）")
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        help="参考剧对应原场/精拆稿路径（可重复传多个；>=2 自动激活 F01/F02 融合联合校验）",
    )
    parser.add_argument("--plan", default=None, help="创作方案路径（可选读取 <!-- GATE-SPEC --> 中的保留项与参考专名）")
    parser.add_argument("--mapping", default=None, help="写作对应路径（可选校验 R05 存在性与去壳/回填）")
    parser.add_argument("--retain", action="append", default=[], help="用户明确指定的保留项（可重复传，自动豁免 R01/R02/R03）")

    # Gate 3 handoff verification
    parser.add_argument("--verify-handoff", action="store_true", help="执行 Gate 3 落盘契约核销")
    parser.add_argument("--project", default=None, help="创作项目根目录（配合 --verify-handoff）")
    parser.add_argument("--version", default=None, help="稿件版本号，如 v1（配合 --verify-handoff）")
    parser.add_argument("--range", dest="scene_range", default=None, help="本批场次范围，如 1-20（配合 --verify-handoff）")

    parser.add_argument("--json", action="store_true", help="输出 JSON 格式报告")
    parser.add_argument("--self-test", action="store_true", help="运行内置回归自测")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    if not args.script and not args.verify_handoff:
        parser.error("请提供待检剧本路径，或指定 --verify-handoff / --self-test。")

    issues: list[dict[str, Any]] = []
    payload: dict[str, Any] = {}

    if args.script:
        script_path = Path(args.script)
        if not script_path.is_file():
            print(f"[ERROR] 剧本文件不存在：{script_path}", file=sys.stderr)
            return 2

        parsed = parse_script_text(script_path.read_text(encoding="utf-8-sig"), str(script_path))
        prev_parsed = None
        if args.prev:
            prev_path = Path(args.prev)
            if not prev_path.is_file():
                print(f"[ERROR] 上批文件不存在：{prev_path}", file=sys.stderr)
                return 2
            prev_parsed = parse_script_text(prev_path.read_text(encoding="utf-8-sig"), str(prev_path))

        spec = parse_gate_spec(Path(args.plan)) if args.plan else {"characters": [], "source_entities": [], "retained_terms": []}
        retained = set(spec.get("retained_terms", [])) | {t.strip() for t in args.retain if t.strip()}

        ref_docs: list[ParsedScript] = []
        for rp in args.ref:
            rpath = Path(rp)
            if not rpath.is_file():
                print(f"[ERROR] 参考文件不存在：{rpath}", file=sys.stderr)
                return 2
            ref_docs.append(parse_script_text(rpath.read_text(encoding="utf-8-sig"), str(rpath), is_reference=True))

        issues.extend(check_g01_structure(parsed))
        issues.extend(check_g02_continuity(parsed, args.expected_scenes, prev_parsed))
        issues.extend(check_reference_gates(parsed, ref_docs, spec, retained))
        cad_issues, cad_meta = check_dialogue_cadence(parsed, ref_docs)
        issues.extend(cad_issues)

        if args.mapping:
            issues.extend(check_mapping_file(Path(args.mapping), ref_docs, spec, retained))

        action_cnt = sum(1 for sc in parsed.scenes for ln in sc.lines if ln.kind == "action")
        dialogue_cnt = sum(1 for sc in parsed.scenes for ln in sc.lines if ln.kind == "dialogue")
        payload["script_stats"] = {
            "path": str(script_path),
            "episodes": len(parsed.ep_headers),
            "scenes": len(parsed.scenes),
            "action_lines": action_cnt,
            "dialogue_lines": dialogue_cnt,
            "cadence": cad_meta,
        }

    if args.verify_handoff:
        if not args.project or not args.version or not args.scene_range:
            parser.error("--verify-handoff 必须同时提供 --project、--version 和 --range。")
        try:
            h_issues, h_meta = verify_handoff(
                Path(args.project),
                args.version,
                args.scene_range,
                args.mode,
                Path(args.script) if args.script else None,
            )
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
        # Avoid duplicating G01/G02 if args.script already checked the exact same file
        if args.script:
            h_issues = [x for x in h_issues if x["code"].startswith("H")]
        issues.extend(h_issues)
        payload["handoff"] = h_meta

    payload["issues"] = issues
    payload["summary"] = summarize(issues)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_report(payload), end="")

    return 1 if payload["summary"]["fail"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
