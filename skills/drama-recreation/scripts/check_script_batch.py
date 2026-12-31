#!/usr/bin/env python3
"""Zero-dependency batch validator & handoff verifier for drama-recreation scripts.

Design philosophy:
  Distinguishes structural errors from advisory signals about writing. Deep story
  rationalization (macro worldview, character personality/emotion, concrete
  causality, and recreation/fusion localization) is handled by Gate 2 semantic
  review in references/writing-gates.md.

Checks:
  P01/P02 [FAIL] Opt-in --check-plan: full plan headings and nonempty sections only
                 (with `--track strict`, `选题判断` is optional).
  G01 [FAIL] Industry-standard screenplay format & clean-body hygiene
             (scene headers, character lists, no spoken dialogue inside △ lines,
             no invalid speakers or bare VO/OS, no leaked breakdown/meta tags,
             no empty scenes or lazy omission placeholders).
  G02 [FAIL] Episode coverage and within-episode continuity (both `1-1` ep-scene and
             `第001场` sequential numbering, plus optional `--prev` continuity).
  R01/F01 [FAIL] Character use of inferred reference names or an explicitly
                 forbidden source term, respecting target names and retained terms.
  R02/F02 [WARN/FAIL] Isolated literal matches (>=12 normalized characters)
                 prompt review. Declared signature_lines or two consecutive,
                 distinct literal matches in source order are hard evidence.
  R03 [WARN] Desensitized wash-copy radar (SequenceMatcher structural similarity
             >=0.60 after masking character names and numbers; advisory only).
  R04 [WARN] Reference-anchored dialogue cadence drift radar (compares spoken
             avg length, <=15-char fast-cut ratio, and >=60-char ratio against
             passed `--ref` scenes; advisory only, never FAIL).
  D01 [WARN] Anti-monologue-packing radar (flags >=85-char spoken / >=110-char OS
             lines and adjacent >=65-char lines by the same speaker; advisory only).
  R05 [FAIL/WARN] Dual-track episode mapping check: strict 1:1 (skeleton/craft/rationalization)
                  or emotion (audience/progression/causality) + landing & track consistency.
  E01/E02 Episode pairing & capacity signals (semantic review still required).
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

RE_LAZY_MARKER = re.compile(
    r"(?:此处省略|此处略|以下略|同上略|其余同理|省略若干|略去\d+|格式参照前文|同上|……略……|\.{3,}略\.{3,})"
    r"(?:[零一二两三四五六七八九十百千万\d]+|若干)?(?:行|字|句|场|段|场次|对白|台词|内容|动作|剧情|打斗|对话|过程)*[。.…]*"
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
    "您拨打的电话暂时无法接通", "请在这里签上您的姓名和联系电话",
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
            stripped = stripped[2:].strip()
            if not RE_EP_HEADER.match(stripped):
                continue

        # Check meta/annotation pollution in target scripts (G01)
        if not is_reference:
            polluted = any(pat.search(stripped) for pat in RE_POLLUTION_LINES)
            if polluted:
                issue = {
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": f"纯净正文混入分析/批注或旧模板标签：{stripped[:50]}",
                }
                if stripped.startswith(("【动作】", "【画面】", "【对话】")):
                    issue["tag"] = stripped[:4]
                parsed.issues.append(issue)
                continue

            # A marker replacing a beat is an omission. Characters may also
            # quote or discuss exactly these words in performed dialogue.
            marker = stripped.removeprefix("△").strip()
            speech = RE_SPEAKER_LINE.match(stripped)
            if speech:
                marker = speech.group(4).strip()
                if not marker.startswith(("（", "(", "【", "[")):
                    marker = ""
            if RE_LAZY_MARKER.fullmatch(marker.strip().rstrip("。").strip("（）()【】[] \t")):
                parsed.issues.append({
                    "severity": "FAIL",
                    "code": "G01",
                    "line": line_no,
                    "message": f"检测到省略占位符：{stripped[:50]}",
                })

        m_ep = RE_EP_HEADER.match(stripped)
        if m_ep:
            current_scene = None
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
            if not is_reference and in_body:
                parsed.issues.append(dict(severity="FAIL", code="G01", line=line_no,
                                          message="集头后先写场头，不得遗漏集首动作或对白。"))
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
        "signature_lines": [],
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
            # A signature is a whole phrase (punctuation included), one per line.
            items = [v.strip()] if key == "signature_lines" else [x.strip() for x in re.split(r"[、,，]+", v.strip()) if x.strip()]
            spec[key].extend(items)
    return spec


# Standalone full-plan check. --plan remains an optional GATE-SPEC reader only.
PLAN_SECTIONS = (
    '受众与回报', '背景与核心设定', '主要人物与关系', '选题判断', '主线与分阶段大纲', '开篇与前三集',
)


def has_plan_content(body: str) -> bool:
    """Look for one non-placeholder finding, not a score or a particular table schema."""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    row_labels = False
    for i, line in enumerate(lines):
        if line.startswith(('#', '```', '~~~')) or re.match(
            r'^(?:characters|source_entities|signature_lines|retained_terms)\s*[:：]', line, re.I
        ):
            continue
        cells = line.removeprefix('|').removesuffix('|').split('|')
        if '|' in line and i + 1 < len(lines) and re.fullmatch(r'[|:\s-]+', lines[i + 1]):
            # A name/field label alone isn't a finding. Other first columns can hold real analysis.
            row_labels = clean_norm(cells[0]) in {
                '项目', '条目', '字段', '维度', '指标', '角色', '角色关系与称谓', '姓名', '人物',
                '集号', '阶段', '阶段集段', '序号',
            }
            continue
        content = '|'.join(cells[1:] if row_labels and len(cells) > 1 else cells)
        for field in re.split(r'[|；;。，,]|[ \t]+(?=[^ \t:：]+[:：])', content):
            value = re.split(r'[:：]', field, maxsplit=1)[-1]
            value = clean_norm(re.sub(r'^[\s*-]*\d+[.、)]', '', value)).lower()
            if not any(ch.isalpha() for ch in value) or value in PLAN_SECTIONS:
                continue
            if re.fullmatch(r'第[一二三\d]+集', value):
                continue
            if re.fullmatch(r'(?:市场)?(?:数据|样本|证据|反馈)?'
                            r'(?:待填写?|待补[充全证]?|待核[实验]?|待确认|待定|待完善|待整理|待分析|待回填|待写|待看|'
                            r'未实证|未验证|(?:暂无|暂缺|无)(?:市场)?(?:数据|样本|证据|反馈)?|空白|占位符?|同上|略|todo|tbd|na|x)+', value):
                continue
            return True
    return False


def check_plan(text: str, track: str | None = None) -> list[dict[str, Any]]:
    """Check the H2 sections in project-records.md; with track='strict', 选题判断 is optional."""
    # Remove whole anchor blocks before stripping ordinary comments, including fake headings.
    text = re.sub(r'<!--\s*GATE-SPEC:BEGIN\s*-->.*?(?:<!--\s*GATE-SPEC:END\s*-->|\Z)|'
                  r'<!--.*?(?:-->|\Z)|^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[ \t]*$|\Z)',
                  lambda m: '\n' * m.group().count('\n'), text, flags=re.I | re.M | re.S)
    issues = []
    seen = {}
    headings = list(re.finditer(r'^ {0,3}(#{1,2})[ \t]+(.*)$', text, re.M))
    for i, heading in enumerate(headings):
        title = re.sub(r'[ \t]+#+$', '', heading[2].strip())
        if heading[1] != '##' or title not in PLAN_SECTIONS:
            continue
        line = text.count('\n', 0, heading.start()) + 1
        if title in seen:
            issues.append(dict(severity='FAIL', code='P01', line=line,
                               message=f'二级标题「{title}」重复，首次在第 {seen[title]} 行。'))
            continue
        seen[title] = line
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        if not has_plan_content(text[heading.end():end]):
            issues.append(dict(severity='FAIL', code='P02', line=line,
                               message=f'「{title}」缺少有效内容，不能只留表头、注释或占位。'))
    required_sections = tuple(
        title for title in PLAN_SECTIONS if not (track == 'strict' and title == '选题判断')
    )
    for title in required_sections:
        if title not in seen:
            issues.append(dict(severity='FAIL', code='P01', line=0, message=f'缺少二级标题「## {title}」。'))
    return issues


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
    *, is_fusion: bool = False,
) -> list[dict[str, Any]]:
    """Run R01/F01 (entity leak), R02/F02 (literal copy), and R03 (desensitized wash-copy radar)."""
    issues: list[dict[str, Any]] = []
    if not ref_docs and not spec.get("source_entities"):
        return issues

    code_entity = "F01" if is_fusion else "R01"
    code_copy = "F02" if is_fusion else "R02"

    approved_names = set(spec.get("characters", []))
    explicit_entities = set(spec.get("source_entities", []))
    target_names = set(approved_names)
    for sc in parsed.scenes:
        target_names.update(sc.characters)

    # 1. R01 / F01: Reference entity leak detection
    entity_sources: dict[str, str] = {}
    for ent in explicit_entities:
        if ent and ent not in retained_terms and ent not in approved_names:
            entity_sources[ent] = "创作方案 source_entities"

    for rdoc in ref_docs:
        rlabel = Path(rdoc.path).name
        rnames = extract_named_entities_from_ref(rdoc)
        for ent in rnames:
            if ent not in retained_terms and ent not in approved_names and ent not in entity_sources:
                entity_sources[ent] = rlabel

    # Explicit source terms are literal bans. Inferred
    # cast names can be ordinary words when they occur inside Chinese prose.
    if entity_sources:
        exemptions = {}
        for ent in entity_sources:
            allowed = approved_names if ent in explicit_entities else target_names
            exemptions[ent] = sorted((t for t in allowed | retained_terms if t != ent and ent in t),
                                      key=len, reverse=True)
        sources = sorted(entity_sources.items())
        for sc in parsed.scenes:
            check_targets = [(sc.raw_line, sc.header, "", "header")]
            check_targets.extend((sc.raw_line, nm, nm, "cast") for nm in sc.characters)
            for ln in sc.lines:
                check_targets.append((ln.raw_line, ln.text, ln.speaker, ln.kind))
            for ln_no, txt, speaker, kind in check_targets:
                for ent, source in sources:
                    if ent != speaker and ent not in txt:
                        continue
                    mention = txt
                    for term in exemptions[ent]:
                        mention = mention.replace(term, "◇")
                    if ent != speaker and ent not in mention:
                        continue
                    if ent not in explicit_entities and ent != speaker:
                        name = re.escape(ent)
                        addressed = kind == "dialogue" and re.match(name + r"[，,！!？?]", mention)
                        actor = kind == "action" and re.search(
                            r"(?:^|[，。；：、\s])" + name +
                            r"(?:把|将|被|向|从|朝|抬|推|站|走|伸|转|冲|说|喊|问|拿|一把)", mention
                        )
                        if not (addressed or actor):
                            continue
                    issues.append({
                        "severity": "FAIL", "code": code_entity, "line": ln_no,
                        "message": f"使用参考专名「{ent}」（来源：{source}）；保留项可用 `--retain` 登记。",
                    })

    # 2. Evaluate unprotected fragments separately. A fixed phrase or retained
    # term in the middle of a line must not exempt an unrelated copied passage.
    if not ref_docs:
        return issues

    protected = {clean_norm(t) for t in BOILERPLATE_PHRASES | retained_terms} - {""}
    separator = re.compile("|".join(map(re.escape, sorted(protected, key=len, reverse=True))))
    signatures = {clean_norm(t) for t in spec.get("signature_lines", [])} - {""}

    def fragments(text: str) -> list[str]:
        return [part for part in separator.split(clean_norm(RE_INLINE_PAREN.sub("", text))) if part]

    ref_pool = []
    for doc_idx, rdoc in enumerate(ref_docs):
        rnames = extract_named_entities_from_ref(rdoc) | set(spec.get("source_entities", []))
        for scene_idx, sc in enumerate(rdoc.scenes):
            for beat, ln in enumerate(sc.lines):
                if ln.kind not in ("action", "dialogue"):
                    continue
                for part in fragments(ln.text):
                    if len(part) >= 10 or any(sig in part for sig in signatures):
                        ref_pool.append(((doc_idx, scene_idx, beat), rdoc.path, ln, part, desensitize_line(part, rnames)))

    ordered_signatures = sorted(signatures, key=lambda sig: (-len(sig), sig))
    for sc in parsed.scenes:
        previous: dict[tuple[int, int, int], set[str]] = {}
        for ln in sc.lines:
            current: dict[tuple[int, int, int], set[str]] = {}
            literal = None
            best_warn = None
            if ln.kind not in ("action", "dialogue"):
                previous = {}
                continue
            for part in fragments(ln.text):
                desens = desensitize_line(part, target_names)
                for key, path, ref_line, ref_part, ref_desens in ref_pool:
                    signature = next((sig for sig in ordered_signatures
                                      if sig in part and sig in ref_part), "")
                    match = signature or longest_common_substring(part, ref_part)
                    if signature or len(match) >= 12:
                        current.setdefault(key, set()).add(match)
                        doc, scene, beat = key
                        consecutive = any(other not in match and match not in other
                                          for other in previous.get((doc, scene, beat - 1), ()))
                        reason = ""
                        if signature:
                            reason = "方案指定的标志性原句"
                        elif consecutive:
                            reason = "相邻两行与同一原场连续重合"
                        score = (bool(reason), len(match))
                        if literal is None or score > literal[0]:
                            literal = (score, reason, match, Path(path).name, ref_line.raw_line)
                    elif min(len(desens), len(ref_desens)) >= 12:
                        sim = structural_similarity(desens, ref_desens)
                        if sim >= 0.60 and (best_warn is None or sim > best_warn[0]):
                            best_warn = (sim, Path(path).name, ref_line.raw_line)
            previous = current
            if literal:
                _, reason, match, label, line = literal
                issues.append({
                    "severity": "FAIL" if reason else "WARN", "code": code_copy, "line": ln.raw_line,
                    "message": f"{reason or '单处字面重合，供回读'}：与参考 `{label}` 第 {line} 行共用「{match}」。",
                })
            elif best_warn:
                sim, label, line = best_warn
                issues.append({
                    "severity": "WARN", "code": "R03", "line": ln.raw_line,
                    "message": f"脱敏句式相似度 {sim:.2f}（参考 `{label}` 第 {line} 行），供回读。",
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
        prev_spoken_heavy: LineEntry | None = None
        for ln in sc.lines:
            if ln.kind != "dialogue":
                prev_spoken_heavy = None
            if ln.kind == "action":
                al = len(re.sub(r"\s+", "", ln.text))
                if al >= 120:
                    issues.append({
                        "severity": "WARN",
                        "code": "D02",
                        "line": ln.raw_line,
                        "message": (
                            f"`△` 画面动作行达 {al} 字（≥120字），疑似把多镜连续动作或小说化背景解释塞入单行；"
                            "可回看这段动作的先后是否容易看懂。"
                        ),
                    })
                continue
            if ln.kind != "dialogue":
                continue
            dl = clean_spoken_length(ln.text)
            if dl <= 0:
                prev_spoken_heavy = None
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
                            "可回听这段独白的情绪推进。"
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
                            "可回看这段话是否撑住当场交锋。"
                        ),
                    })
                if dl >= 65:
                    if prev_spoken_heavy and prev_spoken_heavy.speaker == ln.speaker:
                        issues.append({
                            "severity": "WARN",
                            "code": "D01",
                            "line": ln.raw_line,
                            "message": (
                                f"`{ln.speaker}` 连续两段口播均 ≥65 字（第 {prev_spoken_heavy.raw_line} 行与本行），"
                                "可回看是否重复说明。"
                            ),
                        })
                    prev_spoken_heavy = ln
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
                    f"动作/对白节奏与参考原场有差异（{'；'.join(drifts)}），可对照情绪转折的位置。"
                ),
            })
    elif (not ref_m or ref_m["spoken"]["count"] < 10) and sp["count"] >= 15:
        # D01c fallback batch cadence check when no reference is supplied
        if sp["avg"] > 40.0:
            issues.append({
                "severity": "WARN", "code": "D01", "line": 0,
                "message": f"本批口播均字 {sp['avg']} > 40，可回看长段是否影响情绪推进。",
            })

    if target_m.get("action_count", 0) >= 10 and target_m["action_avg"] > 60.0:
        issues.append({
            "severity": "WARN",
            "code": "D02",
            "line": 0,
            "message": f"本批 `△` 动作行均字 {target_m['action_avg']} > 60，可回看画面是否清楚。",
        })

    cadence_meta: dict[str, Any] = {"target": target_m}
    if ref_m and ref_m["spoken"]["count"] > 0:
        cadence_meta["reference"] = ref_m
    return issues, cadence_meta


def has_record_content(text: str) -> bool:
    """Ignore Markdown scaffolding while accepting even a single written finding."""
    lines = re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines()
    for idx, raw in enumerate(lines):
        line = raw.strip()
        if line.startswith("#") or line.endswith(("：", ":")):
            continue
        if "|" in line and idx + 1 < len(lines) and re.fullmatch(r"[|:\s-]+", lines[idx + 1]):
            continue  # Markdown table header
        for cell in line.strip("|").split("|"):
            value = cell.strip(" \t*-[]")
            if value not in {"待填", "待填写", "待补", "TODO"} and any(ch.isalpha() for ch in value):
                return True
    return False


def check_mapping_file(
    mapping_path: Path,
    ref_docs: list[ParsedScript],
    spec: dict[str, list[str]],
    retained_terms: set[str],
) -> list[dict[str, Any]]:
    """R05: Check that 写作对应 exists, has core columns, and post-write landing is filled."""
    issues: list[dict[str, Any]] = []
    if not mapping_path.is_file():
        issues.append({
            "severity": "FAIL",
            "code": "R05",
            "line": 1,
            "message": f"缺少写作对应文件：`{mapping_path}`（逐集复刻/复刻融合须先按对应轨道记录写作对应）。",
        })
        return issues

    text = mapping_path.read_text(encoding="utf-8-sig").strip()
    if not has_record_content(text):
        issues.append({
            "severity": "FAIL",
            "code": "R05",
            "line": 1,
            "message": f"写作对应文件缺少记录正文：`{mapping_path}`。",
        })
        return issues

    if not any(k in text for k in ("本剧因果", "合理化", "拟实现", "新事件", "新剧落法", "新剧依据", "本剧依据")):
        issues.append({
            "severity": "WARN",
            "code": "R05",
            "line": 1,
            "message": "写作对应未识别到本剧如何承接这一拍的记录，请核对合理化设计或本剧因果。",
        })

    if not any(k in text for k in ("情绪推进与卡点", "原场表现手法", "表现手法", "动作与对白", "动作对白", "演法", "拆句", "短句", "实物", "筋")):
        issues.append({
            "severity": "WARN",
            "code": "R05",
            "line": 1,
            "message": "写作对应未识别到原场表现手法或情绪推进与卡点的记录，请核对已有内容。",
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
                    if col == "受众与期待" or "去壳" in col or "爆款骨架" in col:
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
                        "message": f"写作对应的受众或去壳栏含参考专名：{'、'.join(sorted(leaked))}，供回读。",
                    })
                    break

    return issues


# ---------------------------------------------------------------------------
# Gate 3: Handoff & workspace completeness verifier
# ---------------------------------------------------------------------------


def episode_checks(doc: ParsedScript, expected: int | None = None,
                   start: int | None = None, previous: ParsedScript | None = None) -> list[dict[str, Any]]:
    """Require one ordered, nonempty block of numbered scenes per explicit episode."""
    issues = check_g02_continuity(doc, None, None)

    def fail(message: str, line: int = 1) -> None:
        issues.append({"severity": "FAIL", "code": "G02", "line": line, "message": message})

    ids = [ep for _, ep in doc.ep_headers]
    if not ids:
        fail("缺少独立的第N集集头，不能从场数推算集数。")
        return issues
    first = start if start is not None else ids[0]
    if first < 1 or any(ep != first + i for i, ep in enumerate(ids)):
        fail(f"集号应从第{first}集连续递增，实际为 {ids}。")
    if expected is not None and len(ids) != expected:
        fail(f"预期 {expected} 集，实际 {len(ids)} 集。")
    if len(ids) > 5:
        fail("每批最多 5 集，须在完整集末分批。")
    if previous is not None:
        if not previous.ep_headers or not previous.scenes or previous.scenes[-1].ep_num != previous.ep_headers[-1][1]:
            fail("上批缺少可核实的末集，先核对分集边界。")
        elif ids[0] != previous.ep_headers[-1][1] + 1:
            fail(f"上批止于第{previous.ep_headers[-1][1]}集，本批却从第{ids[0]}集开始。")
    first_scenes = {}
    for sc in doc.scenes:
        if sc.numbering_mode != 'ep-scene' or sc.ep_header_num is None:
            fail("每场必须位于所属集头后，使用集-场编号。", sc.raw_line)
        first_scenes.setdefault(sc.ep_num, sc)
    for line, ep in doc.ep_headers:
        scene = first_scenes.get(ep)
        if not scene or scene.raw_line <= line or scene.scene_num != 1:
            fail(f"第{ep}集为空或未从 {ep}-1 开始。", line)
    return issues


def episode_stats(doc: ParsedScript) -> list[dict[str, int]]:
    rows = {ep: dict(episode=ep, scenes=0, actions=0, dialogue=0, chars=0) for _, ep in doc.ep_headers}
    for scene in doc.scenes:
        if scene.ep_num not in rows:
            continue
        row = rows[scene.ep_num]
        row['scenes'] += 1
        for line in scene.lines:
            if line.kind == 'action':
                row['actions'] += 1
            elif line.kind == 'dialogue':
                row['dialogue'] += 1
                row['chars'] += sum(ch.isalnum() for ch in RE_INLINE_PAREN.sub('', line.text))
    return list(rows.values())


def check_pairs(target: list[dict[str, int]], sources: list[ParsedScript],
                ref_start: int | None, track: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, int]]]:
    issues = []
    refs = []
    for source in sources:
        # Each --ref is a whole episode or an ordered multi-episode excerpt of the same drama.
        for error in episode_checks(source) + check_g01_structure(source):
            issues.append({**error, 'code': 'E01', 'message': f"主案例 {source.path}：{error['message']}"})
        refs.extend(episode_stats(source))
    first = ref_start if ref_start is not None else (target[0]['episode'] if target else 1)
    actual = [row['episode'] for row in refs]
    if not refs or actual != list(range(first, first + len(target))):
        issues.append(dict(severity='FAIL', code='E01', line=0,
                           message=f'主案例应从第{first}集起逐集对应 {len(target)} 集，实际 {actual}；检查缺集、重复、错序或错位。'))
    elif not issues:
        for new, old in zip(target, refs):
            # Advisory only: silent scenes, pauses and a change of staging can justify a large delta.
            a, b = new['chars'], old['chars']
            if abs(a - b) >= 30 and abs(a - b) > b * 0.30:
                if track == 'strict':
                    hint = "回读逐场回合、动作停顿与交锋密度是否演足，不按字数硬凑。"
                elif track == 'emotion':
                    hint = "回读受众期待与情绪变化是否演足，不按字数填戏。"
                else:
                    hint = "回读本集推进与节奏/期待变化是否演足，不按字数填戏。"
                issues.append(dict(severity='WARN', code='E02', line=0,
                                   message=f"第{new['episode']}集对白量 {a} 字，原第{old['episode']}集 {b} 字，{hint}"))
    return issues, [] if any(i["severity"] == "FAIL" for i in issues) else refs


TRACK_LABELS = {
    'strict': '一比一复刻（骨架与演法级）',
    'emotion': '情绪复刻（受众回报级）',
}


def detect_declared_track(lines: list[str]) -> tuple[str | None, int]:
    """Detect optional `复刻轨道：...` declaration outside markdown tables."""
    for line_no, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith('|'):
            continue
        m = re.search(r"复刻轨道\s*[*`]*\s*[:：]\s*([^\n]+)", stripped)
        if not m:
            continue
        val = re.sub(r"[*`（）()【】\[\]]", " ", m.group(1)).strip()
        head = val.split()[0].lower() if val else ""
        if head in ('strict', '一比一复刻', '一比一融合复刻', '骨架与演法级') or (
            ('一比一' in val or re.search(r'\bstrict\b', val, re.I)) and '情绪' not in val and not re.search(r'\bemotion\b', val, re.I)
        ):
            return 'strict', line_no
        if head in ('emotion', '情绪复刻', '情绪融合复刻', '受众回报级', '受众情绪级') or (
            ('情绪' in val or re.search(r'\bemotion\b', val, re.I)) and '一比一' not in val and not re.search(r'\bstrict\b', val, re.I)
        ):
            return 'emotion', line_no
    return None, 0


def check_episode_mapping(
    path: Path, episodes: list[int], ref_start: int | None, track: str | None = None
) -> list[dict[str, Any]]:
    """Validate per-episode mapping rows for both strict 1:1 and emotion recreation tracks."""
    rows = []
    keys = ('新集', '原集', '写后实际落点')
    strict_cols = ('去壳骨架与原集卡点', '原场表现手法', '合理化设计')
    strict_markers = ('去壳骨架与原集卡点', '原场表现手法')
    emotion_cols = ('受众与期待', '情绪推进与卡点', '本剧因果')
    indices = None
    legacy_line = None

    lines = path.read_text(encoding='utf-8-sig').splitlines()
    declared_track, declared_line = detect_declared_track(lines)
    if track and declared_track and track != declared_track:
        return [dict(
            severity='FAIL', code='R05', line=declared_line,
            message=f"{path.name}：表前声明复刻轨道为「{TRACK_LABELS[declared_track]}」，与命令行 `--track {track}` 冲突，请核对轨道。",
        )]
    effective_track = track or declared_track

    def fail(message: str, line: int = 0) -> list[dict[str, Any]]:
        return [dict(severity='FAIL', code='R05', line=line or line_no, message=f'{path.name}：{message}')]

    line_no = 0
    for line_no, raw in enumerate(lines, 1):
        if not raw.strip().startswith('|'):
            indices = None
            continue
        cells = [c.strip().strip('`*').strip() for c in raw.strip()[1:].removesuffix('|').split('|')]
        if all(k in cells for k in keys):
            has_strict = any(k in cells for k in strict_markers)
            has_emotion = any(k in cells for k in emotion_cols)
            if effective_track == 'strict':
                if has_emotion and not has_strict:
                    return fail(
                        f"当前按一比一复刻（strict）核验，但逐集表为情绪复刻表头，请核对轨道或改用一比一列（{'、'.join(strict_cols)}）。"
                    )
                columns = keys + strict_cols
            elif effective_track == 'emotion':
                if has_strict and not has_emotion:
                    return fail(
                        f"当前按情绪复刻（emotion）核验，但逐集表为一比一复刻表头，请核对轨道或改用情绪列（{'、'.join(emotion_cols)}）。"
                    )
                columns = keys + emotion_cols
            elif has_strict and has_emotion:
                columns = keys + strict_cols + emotion_cols
            elif has_strict:
                columns = keys + strict_cols
            elif has_emotion:
                columns = keys + emotion_cols
            else:
                columns = keys
                legacy_line = line_no
            for key in columns:
                if cells.count(key) != 1:
                    return fail(f'逐集表缺少或重复「{key}」列。')
            indices = {key: cells.index(key) for key in columns}
        elif indices and not re.fullmatch(r'[|:\s-]+', raw):
            if max(indices.values()) >= len(cells):
                return fail('逐集表缺列。')
            new, old = cells[indices['新集']], cells[indices['原集']]
            if not all(re.fullmatch(r'(?:第\s*\d+\s*集|\d+)', x) for x in (new, old)):
                return fail('新集或原集集号缺失或格式错误。')
            for key, index in indices.items():
                if key in ('新集', '原集'):
                    continue
                value = cells[index].strip('。')
                if not has_record_content(value) or value in ('待回填', '待写', '待核', '已对齐', '已落实', '同上', '待定'):
                    return fail(f'{new}：「{key}」缺失或未回填。')
            rows.append(tuple(int(x.strip('第集')) for x in (new, old)))
    first = ref_start if ref_start is not None else (episodes[0] if episodes else 1)
    if not rows or rows != [(ep, first + i) for i, ep in enumerate(episodes)]:
        return [dict(severity='FAIL', code='R05', line=0,
                     message=f'{path.name} 需逐集一行（新集、原集、写后实际落点及对应轨道列），核对集号、顺序及遗漏。')]
    if legacy_line is not None:
        return [dict(severity='WARN', code='R05', line=legacy_line,
                     message=f'{path.name}：旧表只核集号与落点；新写批次请按轨道补齐一比一复刻列（去壳骨架与原集卡点、原场表现手法、合理化设计）或情绪复刻列（受众与期待、情绪推进与卡点、本剧因果）。')]
    return []


def parse_range_arg(range_str: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*0*(\d+)\s*[-－—~至]\s*0*(\d+)\s*", range_str)
    if not m:
        raise ValueError(f"无效的范围格式 `{range_str}`，应类似 `1-5` 或 `006-010`。")
    start, end = int(m.group(1)), int(m.group(2))
    if start <= 0 or end < start:
        raise ValueError(f"无效的范围起止：`{start}-{end}`。")
    return start, end


def file_range(path: Path, unit: str) -> tuple[int, int] | None:
    match = re.fullmatch(rf'第?(\d+)(?:{unit}?\s*[-－—~至_]\s*第?(\d+))?{unit}', path.stem)
    if not match:
        return None
    return int(match[1]), int(match[2] or match[1])


def summary_ranges(directory: Path, unit: str) -> list[tuple[int, int, Path]]:
    groups = []
    for path in sorted(directory.glob('*.md')):
        pair = file_range(path, unit)
        if pair and path.is_file() and 0 < pair[0] <= pair[1] < pair[0] + 5:
            groups.append((*pair, path))
    return groups


def find_range_file(directory: Path, start: int, end: int, unit: str) -> Path | None:
    candidates = [p for p in directory.glob('*') if p.is_file() and p.suffix in ('.txt', '.md')
                  and file_range(p, unit) == (start, end)]
    return candidates[0] if len(candidates) == 1 else None


def verify_handoff(
    project_dir: Path,
    version: str,
    range_str: str,
    mode: str | None,
    explicit_script: Path | None,
    *, previous: ParsedScript | None = None, legacy: bool = False,
    ref_start: int | None = None, track: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    unit = "场" if legacy else "集"
    start, end = parse_range_arg(range_str)
    expected_count = end - start + 1
    meta: dict[str, Any] = {
        "project": str(project_dir),
        "version": version,
        "range": f"{start}-{end}",
        "unit": unit,
        ("expected_scenes" if legacy else "expected_episodes"): expected_count,
        "checked_files": {},
    }
    if track:
        meta["track"] = track

    if not project_dir.is_dir():
        issues.append({
            "severity": "FAIL",
            "code": "H01",
            "line": 0,
            "message": f"创作项目目录不存在：`{project_dir}`",
        })
        return issues, meta

    # 1. Clean script file in 正文/<version>/
    script_file = explicit_script or find_range_file(project_dir / "正文" / version, start, end, unit)
    if script_file is None or not script_file.is_file():
        issues.append({
            "severity": "FAIL",
            "code": "H01",
            "line": 0,
            "message": f"未在 `正文/{version}/` 找到覆盖 `{start}-{end}` {unit}的纯净正文文件。",
        })
    else:
        meta["checked_files"]["script"] = str(script_file)
        parsed = parse_script_text(script_file.read_text(encoding="utf-8-sig"), str(script_file))
        issues.extend(check_g01_structure(parsed))
        if legacy:
            issues.extend(check_g02_continuity(parsed, expected_count, previous))
        else:
            issues.extend(episode_checks(parsed, expected_count, start, previous))
            stored = find_range_file(project_dir / "正文" / version, start, end, unit)
            if not stored or script_file.resolve() != stored.resolve():
                issues.append(dict(severity="FAIL", code="H01", line=0, message="正文路径或文件名与该版本唯一集范围不符。"))

    ver_docs = project_dir / "稿件资料" / version

    # 2. Check record in 稿件资料/<version>/检查记录/
    check_rec = find_range_file(ver_docs / "检查记录", start, end, unit)
    if check_rec is None:
        issues.append({
            "severity": "FAIL",
            "code": "H02",
            "line": 0,
            "message": f"未在 `稿件资料/{version}/检查记录/` 找到对应 `{start}-{end}` {unit}的检查记录文件。",
        })
    else:
        meta["checked_files"]["check_record"] = str(check_rec)
        rec_text = check_rec.read_text(encoding="utf-8-sig").strip()
        if not has_record_content(rec_text):
            issues.append({
                "severity": "FAIL",
                "code": "H02",
                "line": 0,
                "message": f"检查记录文件缺少记录正文：`{check_rec}`",
            })

    # 3. Five-episode summaries; a later batch may have extended a tail group.
    five_dir = ver_docs / f"五{unit}概括"
    groups = summary_ranges(five_dir, unit)
    found_groups = []
    cursor = start
    while cursor <= end:
        covering = [group for group in groups if group[0] <= cursor <= group[1]]
        if len(covering) == 1:
            first, last, path = covering[0]
            overlaps = any(other_path != path and other_start <= last and first <= other_end
                           for other_start, other_end, other_path in groups)
            if not overlaps and (last >= end or last == first + 4) and (legacy or has_record_content(path.read_text(encoding="utf-8-sig"))):
                found_groups.append(path.name)
                cursor = last + 1
                continue
        issues.append({
            "severity": "FAIL", "code": "H03", "line": 0,
            "message": f"五{unit}概括在第 {cursor} {unit}缺组、空白、重叠或中途截断，请核对该处的分组范围。",
        })
        break
    meta["checked_files"]["five_scene_summaries" if legacy else "five_episode_summaries"] = found_groups

    # 4. Batch handoff in 稿件资料/<version>/批次交接/
    handoff_file = find_range_file(ver_docs / "批次交接", start, end, unit)
    if handoff_file is None:
        issues.append({
            "severity": "FAIL",
            "code": "H04",
            "line": 0,
            "message": f"未在 `稿件资料/{version}/批次交接/` 找到对应 `{start}-{end}` {unit}的交接文件。",
        })
    else:
        meta["checked_files"]["batch_handoff"] = str(handoff_file)
        if not legacy and not has_record_content(handoff_file.read_text(encoding="utf-8-sig")):
            issues.append(dict(severity="FAIL", code="H04", line=0, message="批次交接缺少记录正文。"))

    # 5. Writing mapping (required for recreation / fusion / imitation)
    mapping_file = find_range_file(ver_docs / "写作对应", start, end, unit)
    if mapping_file is not None:
        meta["checked_files"]["writing_mapping"] = str(mapping_file)
        if not legacy and mode in ("recreation", "fusion") and expected_count <= 5:
            issues.extend(check_episode_mapping(mapping_file, list(range(start, end + 1)), ref_start, track=track))
    elif mode in ("recreation", "fusion", "imitation"):
        issues.append({
            "severity": "FAIL",
            "code": "H05",
            "line": 0,
            "message": f"模式 `{mode}` 缺少 `稿件资料/{version}/写作对应/` 下对应 `{start}-{end}` {unit}的写作对应文件。",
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
    if "plan_path" in payload:
        track_note = f"（一比一复刻轨道，选题判断可选）" if payload.get("track") == "strict" else "（完整六节）"
        lines.append(f"立项方案：{payload['plan_path']}{track_note} ｜ 仅核对章节标题与内容非空，不评估创作质量。")
    if "script_stats" in payload:
        st = payload["script_stats"]
        track_part = f" ｜ 复刻轨道 {TRACK_LABELS[st['track']]}" if st.get("track") else ""
        lines.append(
            f"正文统计：{st['path']} ｜ 集头 {st['episodes']} / 场次 {st['scenes']} / "
            f"动作行 {st['action_lines']} / 对白行 {st['dialogue_lines']}{track_part}"
        )
        def describe(row: dict[str, int]) -> str:
            return (f"第{row['episode']}集 {row['scenes']}场 / 动作{row['actions']}行 / "
                    f"对白{row['dialogue']}行 {row['chars']}字")
        refs = st.get("reference_episodes", [])
        for i, row in enumerate(st.get("by_episode", [])):
            lines.append(describe(row) + (" ｜ 主案例" + describe(refs[i]) if i < len(refs) else ""))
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
        hf_track = f" ｜ 复刻轨道 {TRACK_LABELS[hf['track']]}" if hf.get("track") else ""
        lines.append(
            f"落盘核销：{hf['project']} ｜ 版本 {hf['version']} ｜ 范围 {hf['range']} {hf['unit']}{hf_track}"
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
△陆景琛推开窗，谢凛站起身。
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

    signature_spec = {"signature_lines": ["你拿着这五十万滚出京城，以后别再纠缠陆家半步"]}
    i_leak = check_reference_gates(parse_script_text(recreation_leak_copy, "t1.txt"), [p_ref_a], signature_spec, set())
    assert_case(
        "5. 复刻参考人名泄漏(R01) + 原句照抄(R02) 均应拦截",
        {x["code"] for x in i_leak if x["severity"] == "FAIL"} == {"R01", "R02"},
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
△顾寒舟把账册摔到谢凛面前。
谢凛：账册里的三笔亏空，今天不交代清楚谁也别想迈出大门！
"""
    i_fus = check_reference_gates(parse_script_text(fusion_bad, "f.txt"), [p_ref_a, p_ref_b],
                                  {"signature_lines": ["账册里的三笔亏空，今天不交代清楚谁也别想迈出大门"]}, set(), is_fusion=True)
    assert_case(
        "9. 多剧融合显式使用 F01/F02 联合拦截",
        {x["code"] for x in i_fus if x["severity"] == "FAIL"} == {"F01", "F02"},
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

        h_issues, _ = verify_handoff(proj, "v1", "1-2", "recreation", None, legacy=True)
        assert_case("10. Gate 3 落盘齐备核销（完整项目）应 PASS", not h_issues, str(h_issues))

        # Remove 推进情绪与表现手法.md and verify H06 WARN
        (proj / "稿件资料" / "v1" / "推进情绪与表现手法.md").unlink()
        h_craft_miss, _ = verify_handoff(proj, "v1", "1-2", "recreation", None, legacy=True)
        assert_case(
            "10b. Gate 3 缺失推进情绪与表现手法卡应触发 H06 WARN",
            any(x["code"] == "H06" and x["severity"] == "WARN" for x in h_craft_miss),
            str(h_craft_miss),
        )
        (proj / "稿件资料" / "v1" / "推进情绪与表现手法.md").write_text("# 动作与对白表现手法卡\n", encoding="utf-8")

        # Remove check record and verify H02 FAIL
        (proj / "稿件资料" / "v1" / "检查记录" / "第001-002场.md").unlink()
        h_miss, _ = verify_handoff(proj, "v1", "1-2", "recreation", None, legacy=True)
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

        docs = proj / "稿件资料" / "v1"
        record = docs / "检查记录" / "第001-002场.md"
        for label, mapping, review, empty in (
            ("短实录", "骨：逼签。筋：撕纸。合理化：欠条抵租。写后：撕欠条。", "钥匙仍在阿禾手里。", False),
            ("空表和标题", "| 目标 | 写后 |\n|---|---|\n|  |  |", "# 检查记录\n" + "。" * 40, True),
            ("空白", " \n", "", True),
        ):
            bad_map.write_text(mapping, encoding="utf-8")
            record.write_text(review, encoding="utf-8")
            mapping_issues = check_mapping_file(bad_map, [], {}, set())
            handoff_issues, _ = verify_handoff(proj, "v1", "1-2", "recreation", None, legacy=True)
            assert_case("R05/H02 " + label,
                        any(i["severity"] == "FAIL" for i in mapping_issues) == empty
                        and any(i["code"] == "H02" for i in handoff_issues) == empty)

        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO

        def cli(*args: str) -> tuple[int, list[str]]:
            output = StringIO()
            with redirect_stdout(output):
                status = main([*args, "--legacy-scenes", "--json"])
            return status, [issue["code"] for issue in json.loads(output.getvalue())["issues"]
                            if issue["severity"] == "FAIL"]

        current = proj / "正文" / "v1" / "第004-005场.txt"
        standard = "第004场 日 内 店铺\n人物：阿禾\n△阿禾推门。\n阿禾：有人吗？\n第005场 夜 外 门口\n人物：阿禾\n△门开了。\n"
        prev = proj / "正文" / "v1" / "第003场.txt"
        prev_text = "第003场 夜 外 店门\n人物：阿禾\n△灯灭了。\n"
        for folder in ("检查记录", "批次交接", "写作对应"):
            (docs / folder / "第004-005场.md").write_text("阿禾已进店。", encoding="utf-8")
        summaries = docs / "五场概括"
        (summaries / "第001-002场.md").rename(summaries / "第001-005场.md")
        handoff = ["--verify-handoff", "--project", str(proj), "--version", "v1", "--range", "4-5",
                   "--mode", "recreation"]
        for tag_line in ("【动作】阿禾抬头。", "【画面】店门开了。", "【对话】阿禾：进来。"):
            current.write_text(standard + tag_line, encoding="utf-8")
            assert_case("G01 正文、独立和联合核销均拦 " + tag_line,
                        all(cli(*args) == (1, ["G01"]) for args in
                            ([str(current)], handoff, [str(current), *handoff])))
            current.write_text(standard, encoding="utf-8")
            prev.write_text(prev_text + tag_line, encoding="utf-8")
            assert_case("G01 三种入口均检查 --prev " + tag_line,
                        all(cli(*args, "--prev", str(prev)) == (1, ["G01"]) for args in
                            ([str(current)], handoff, [str(current), *handoff])))
        prev.write_text(prev_text + "阿禾 VO：灯灭了。", encoding="utf-8")
        assert_case("--prev 不重审无关历史格式，正式正文及交付通过",
                    cli(str(current), *handoff, "--prev", str(prev)) == (0, []))
        with redirect_stderr(StringIO()):
            try:
                cli(str(current), "--allow-tagged-format")
            except SystemExit as error:
                assert_case("已废弃的标签开关返回用法错误", error.code == 2)
            else:
                assert_case("已废弃的标签开关返回用法错误", False)
        assert_case("H03 新批 4-5 复用 1-5 文件；回查 1-2 也能使用已扩展尾组",
                    "H03" not in cli(*handoff, "--range", "1-2")[1])
        prev.write_text(prev.read_text(encoding="utf-8").replace("003", "002"), encoding="utf-8")
        assert_case("CLI 正式格式仍拦跨批断号", cli(str(current), "--prev", str(prev)) == (1, ["G02"]))
        assert_case("CLI 联合核销仍检查交付范围场数",
                    "G02" in cli(str(current), *handoff, "--range", "4-6")[1])
        (summaries / "第006-009场.md").write_text("阿禾离开。", encoding="utf-8")
        assert_case("H03 跨两个分组核销", "H03" not in cli(*handoff, "--range", "4-9")[1])
        (summaries / "第006-009场.md").rename(summaries / "第007-009场.md")
        assert_case("H03 中间缺第六场仍拦", "H03" in cli(*handoff, "--range", "4-9")[1])
        (summaries / "第001-005场.md").rename(summaries / "第001-020场.md")
        assert_case("H03 超宽概括不能充当五场概括", "H03" in cli(*handoff)[1])

        plan = proj / "方案.md"
        plan.write_text("<!-- GATE-SPEC:BEGIN -->\nsignature_lines: 空箱子，赎人命。\n"
                        "signature_lines: 不见印，不开仓。\n<!-- GATE-SPEC:END -->", encoding="utf-8")
        reference = proj / "原剧.txt"
        reference.write_text("第001场 夜 内 柜台\n人物：店主\n店主：空箱子，赎人命。", encoding="utf-8")
        current.write_text("第004场 日 内 店铺\n人物：阿禾\n阿禾：空箱子，赎人命。", encoding="utf-8")
        assert_case("CLI 方案标志性短句硬拦，显式保留可放行", cli(
            str(current), "--ref", str(reference), "--plan", str(plan)) == (1, ["R02"])
            and cli(str(current), "--ref", str(reference), "--plan", str(plan),
                    "--retain", "空箱子，赎人命。") == (0, []))

        # The same optional anchor file is not a complete plan. Only --check-plan cares.
        def plan_cli(text: str, *extra: str) -> tuple[int, list[str]]:
            plan.write_text(text, encoding="utf-8-sig")
            output = StringIO()
            with redirect_stdout(output):
                status = main(["--check-plan", str(plan), *extra, "--json"])
            report = json.loads(output.getvalue())
            return status, [i["code"] for i in report["issues"]]

        anchors = plan.read_text(encoding="utf-8")
        full = ("## 受众与回报\n被排挤的孩子盼父亲站出来。市场数据：待核\n"
                "## 背景与核心设定\n驿站只给家眷留车位。\n"
                "## 主要人物与关系\n|角色|选择|\n|---|---|\n|父亲|弃车陪儿子步行|\n"
                "## 选题判断\n- 风险：弃车的代价不够直观。\n"
                "## 主线与分阶段大纲\n父子从分开到同行。\n## 开篇与前三集\n")
        complete = full + "第1集：儿子把伞偏向父亲。\n" + anchors
        strict_plan_no_scoring = complete.replace("## 选题判断\n- 风险：弃车的代价不够直观。\n", "")
        assert_case("完整方案允许表格、单集与市场待核", plan_cli(complete) == (0, []))
        assert_case("一比一复刻方案允许省略选题判断，默认/情绪轨仍必查",
                    plan_cli(strict_plan_no_scoring, "--track", "strict") == (0, [])
                    and plan_cli(strict_plan_no_scoring) == (1, ["P01"])
                    and plan_cli(strict_plan_no_scoring, "--track", "emotion") == (1, ["P01"]))
        assert_case("一比一复刻方案若写了选题判断仍须非空",
                    plan_cli(complete.replace("- 风险：弃车的代价不够直观。", "待补"), "--track", "strict") == (1, ["P02"]))
        assert_case("方案首列分析不能被待核的市场数据抵消", plan_cli(
            full + "|首场分析|市场数据|\n|---|---|\n|父亲弃车才让儿子相信自己没被抛下|待核|") == (0, []))
        assert_case("方案只认同名二级标题", plan_cli(complete.replace('## 选题判断', '### 选题判断')) == (1, ['P01']))
        assert_case("方案重复标题", plan_cli(complete + '\n## 选题判断\n补证') == (1, ['P01']))
        for label, empty in (
            ('空节', ''), ('仅表头', '|集号|行动|\n|:---|---:|'), ('空表项', '集号|行动\n---|---\n第1集|待补'),
            ('仅注释', '<!--\n## 选题判断\n不能算正文\n-->'), ('仅锚点', anchors),
            ('围栏示例', '```md\n## 选题判断\n示例内容\n```'), ('仅空字段', '- **开篇**：___\n- 结果：'),
            ('整行空项', '**开篇**：___ **主线**：___'), ('仅待核', '市场数据：待核（无样本）'),
            ('仅市场未实证', '受众：待分析；市场未实证'), ('仅未提供数据', '暂无市场数据'),
            ('仅集号', '第2集'), ('仅角色名', '|角色、关系与称谓|选择|\n|---|---|\n|林秋|待定|'),
            ('仅占位', '1. 待填\n- [TODO]\n第1集：待核。'), ('其他章节', '## 附录\n真实但不属于开篇。'),
        ):
            assert_case('方案' + label, plan_cli(full + empty) == (1, ['P02']))
        with redirect_stderr(StringIO()):
            assert_case('方案文件错误返回 2', main(['--check-plan', str(proj / '缺失.md')]) == 2)
            try:
                main(['--check-plan', str(plan), '--plan', str(plan)])
            except SystemExit as exc:
                assert_case('方案检查与旧 --plan 隔离', exc.code == 2)
            else:
                assert_case('方案检查与旧 --plan 隔离', False)

    # Episode-first CLI: separate fixture so old scene ranges cannot accidentally satisfy it.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        docs = root / "稿件资料/v1"
        body = root / "正文/v1/第004-005集.txt"
        body.parent.mkdir(parents=True)
        for folder in ("检查记录", "写作对应", "批次交接", "五集概括"):
            (docs / folder).mkdir(parents=True)
        for name in ("人物与核心设定", "当前剧情状态", "推进情绪与表现手法"):
            (docs / (name + ".md")).write_text("小林接班。", encoding="utf-8")
        (root / "项目索引.md").write_text("v1 第4至5集", encoding="utf-8")
        for name in ("检查记录", "批次交接"):
            (docs / name / "第004-005集.md").write_text("小林已接班。", encoding="utf-8")
        mapping = docs / "写作对应/第004-005集.md"
        legacy_table = ("| 新集 | 原集 | 写后实际落点 | 合理化设计 | 表现手法 |\n|---|---|---|---|---|\n"
                 "| 4 | 第4集 | 小林坐下 | 接班 | 动作 |\n| 第5集 | 5 | 小林下班 | 锁门 | 停顿 |\n")
        table = ("| 新集 | 原集 | 受众与期待 | 情绪推进与卡点 | 本剧因果 | 写后实际落点 |\n"
                 "|---|---|---|---|---|---|\n"
                 "| 4 | 第4集 | 被当临时工的人盼被接纳 | 担心被赶走到第一次获准留下 | 老师傅交出座位 | 小林坐下 |\n"
                 "| 第5集 | 5 | 新人盼独立值班 | 受托到独自守完夜班 | 小林接下钥匙 | 小林下班 |\n")
        mapping.write_text(table, encoding="utf-8")
        ep4 = "第4集\n4-1 日 内 值班室\n人物：小林\n△小林坐下。\n"
        ep5 = "第5集\n5-1 夜 外 走廊\n人物：小林\n小林：下班了。\n"
        body.write_text(ep4 + ep5, encoding="utf-8")
        sources = []
        for ep in (4, 5):
            path = root / f"原{ep}.md"
            path.write_text(f"## 第{ep}集【时长未取得】\n> [技法] 对照\n### {ep}-1 日 内 书房\n人物：老张\n"
                            f"△老张推窗。\n### {ep}-2 日 外 庭院\n人物：老张\n老张：" + "啊" * 50, encoding="utf-8")
            sources.extend(["--ref", str(path)])

        def run(*args: str) -> list[str]:
            output = StringIO()
            with redirect_stdout(output):
                main([*args, "--json"])
            return [i["code"] for i in json.loads(output.getvalue())["issues"]]

        gate = [str(body), "--mode", "recreation", "--mapping", str(mapping), "--range", "4-5"]
        verify = ["--verify-handoff", "--mode", "recreation", "--project", str(root), "--version", "v1", "--range", "4-5"]
        assert_case("逐集对应允许不同场数，同一剧多文件，容量明显偏离只警告", run(*gate, *sources) == ["E02", "E02"])
        assert_case("拒绝文件名与实际范围不符", "G02" in run(str(body), "--range", "5-6"))
        assert_case("按集限量不按场限量", "G02" in run(str(body), "--expected-episodes", "1")
                    and not run(str(body), "--expected-episodes", "2"))
        assert_case("普通逐集复刻缺对应表退回", "R05" in run(str(body), "--mode", "recreation", *sources))
        assert_case("主案例缺集、错序、重复均拦", all("E01" in run(*gate, *args) for args in
                    (sources[:2], sources[2:] + sources[:2], sources[:2] * 2)))
        assert_case("辅助参考不计入主案例集数", "E01" not in run(*gate, *sources, "--mode", "fusion", "--aux-ref", sources[1]))
        assert_case("逐集复刻融合仍要求主案例配对和辅助来源",
                    "E01" in run(*gate, *sources, "--mode", "fusion") and
                    "E01" in run(*gate, *sources[:2], "--mode", "fusion", "--aux-ref", sources[3]))
        assert_case("非复刻模式多参考不要求逐集对应或完整方案", all(
            not run(str(body), *mode, *sources[2:], *sources[:2], "--plan", str(mapping))
            for mode in ([], ["--mode", "adaptation"], ["--mode", "continuation"], ["--mode", "imitation"])))
        assert_case("同场数不同集数、错范围、缺集头、空集、首场未重置均拦", all(
            episode_checks(parse_script_text(sample), 2, 4) for sample in (
                ep4 + ep5.replace("第5集\n5-1", "4-2"), ep4 + ep5.replace("5", "6"), ep4[4:] + ep5,
                ep4 + "第5集", ep4.replace("4-1", "4-2") + ep5, ep4 + "第4集\n" + ep5)))
        assert_case("跨批按末集衔接，不跨批拆集", "G02" in run(str(body), "--prev", sources[1])
                    and not episode_checks(parse_script_text(ep5), previous=parse_script_text(ep4)))
        assert_case("五集概括缺失", "H03" in run(*verify))
        group = docs / "五集概括/第001-005集.md"
        group.write_text("前五集已交班。", encoding="utf-8")
        assert_case("实际核销起止集与追加尾组", run(*verify) == [] and run(*gate, *sources, *verify) == ["E02", "E02"])
        for label, invalid in (("缺情绪列", table.replace("情绪推进与卡点", "原场表现手法")),
                               ("受众占位", table.replace("新人盼独立值班", "待补")),
                               ("空推进", table.replace("受托到独自守完夜班", "")),
                               ("空因果", table.replace("老师傅交出座位", "同上")),
                               ("重复列", table.replace("本剧因果", "受众与期待"))):
            mapping.write_text(invalid, encoding="utf-8")
            assert_case("逐集新表" + label, "R05" in run(*gate, *sources) and "R05" in run(*verify)
                        and check_episode_mapping(mapping, [4, 5], None)[0]["severity"] == "FAIL")
        assert_case("非复刻模式核销不要求主案例配对", all(
            not run(*verify, "--mode", mode) for mode in ("adaptation", "continuation", "imitation")))
        mapping.write_text(legacy_table, encoding="utf-8")
        previous = check_episode_mapping(mapping, [4, 5], None)
        assert_case("旧逐集表兼容但提示补对应轨道列；显式 --track 强拦旧表",
                    len(previous) == 1 and previous[0]["severity"] == "WARN" and run(*verify) == ["R05"]
                    and check_episode_mapping(mapping, [4, 5], None, track="strict")[0]["severity"] == "FAIL"
                    and check_episode_mapping(mapping, [4, 5], None, track="emotion")[0]["severity"] == "FAIL")

        strict_table = (
            "复刻轨道：一比一复刻\n\n"
            "| 新集 | 原集 | 来源与版本 | 集内定位 | 去壳骨架与原集卡点 | 原场表现手法 | 合理化设计 | 写后实际落点 |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| 4 | 第4集 | 甲剧 v1 | 4-1 → 4-1 | 两次试探后交出座位 | 停顿后让位＋短句收口 | 老师傅让出值班椅 | 小林坐下 |\n"
            "| 第5集 | 5 | 甲剧 v1 | 5-1 → 5-1 | 独自守夜锁门收尾 | 沉默锁门留悬念 | 小林独自守完夜班 | 小林下班 |\n"
        )
        mapping.write_text(strict_table, encoding="utf-8")
        assert_case("一比一复刻正式表 0 WARN（自动识别、显式 strict 及融合核销均通过）",
                    check_episode_mapping(mapping, [4, 5], None) == []
                    and run(*verify) == []
                    and run(*verify, "--track", "strict") == []
                    and run(*gate, *sources, "--track", "strict") == ["E02", "E02"]
                    and run(*gate, *sources, "--mode", "fusion", "--track", "strict", "--aux-ref", sources[1]) == ["E02", "E02"])
        for label, invalid in (("缺骨架列", strict_table.replace("去壳骨架与原集卡点", "骨架")),
                               ("空手法", strict_table.replace("停顿后让位＋短句收口", "待补")),
                               ("空合理化", strict_table.replace("老师傅让出值班椅", "同上"))):
            mapping.write_text(invalid, encoding="utf-8")
            assert_case("一比一复刻表" + label, "R05" in run(*gate, *sources, "--track", "strict")
                        and check_episode_mapping(mapping, [4, 5], None, track="strict")[0]["severity"] == "FAIL")
        mapping.write_text(strict_table, encoding="utf-8")
        assert_case("一比一表与 --track emotion 冲突硬拦 R05",
                    check_episode_mapping(mapping, [4, 5], None, track="emotion")[0]["severity"] == "FAIL"
                    and "R05" in run(*verify, "--track", "emotion"))
        mapping.write_text(strict_table.replace("复刻轨道：一比一复刻\n\n", ""), encoding="utf-8")
        assert_case("无表前声明的一比一表仍可与 --track emotion 冲突硬拦",
                    check_episode_mapping(mapping, [4, 5], None, track="emotion")[0]["severity"] == "FAIL")
        mapping.write_text("复刻轨道：一比一复刻\n\n" + table, encoding="utf-8")
        assert_case("表前声明一比一但填情绪表自动硬拦 R05",
                    check_episode_mapping(mapping, [4, 5], None)[0]["severity"] == "FAIL")
        mapping.write_text(table, encoding="utf-8")
        assert_case("情绪复刻表显式 --track emotion 通过，传 --track strict 硬拦",
                    run(*verify, "--track", "emotion") == []
                    and check_episode_mapping(mapping, [4, 5], None, track="strict")[0]["severity"] == "FAIL")
        with redirect_stderr(StringIO()):
            try:
                main([str(body), "--mode", "continuation", "--track", "strict"])
            except SystemExit as exc:
                assert_case("非复刻模式拒绝 --track", exc.code == 2)
            else:
                assert_case("非复刻模式拒绝 --track", False)
        overlap = docs / "五集概括/第004-005集.md"
        overlap.write_text("重复。", encoding="utf-8")
        assert_case("五集概括重叠", "H03" in run(*verify))
        for problem, invalid in (("错位", table.replace("第4集", "3")), ("空落点", table.replace("小林坐下", "待回填")),
                                 ("缺行", table.split("| 第5集")[0])):
            mapping.write_text(invalid, encoding="utf-8")
            assert_case("写作对应" + problem, "R05" in run(*gate, *sources) and "R05" in run(*verify))
        mapping.write_text(table.replace("第4集", "8").replace("| 5 |", "| 9 |"), encoding="utf-8")
        assert_case("确认偏移才允许跨号映射", "R05" not in run(*verify, "--ref-start", "8"))
        assert_case("场文件不顶替集文件", file_range(Path("第004-005场.md"), "集") is None
                    and file_range(Path("第001-005集.md"), "集") != (5, 5))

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

    def scene(body: str, cast: str = "阿禾") -> ParsedScript:
        return parse_script_text(f"第001场 夜 内 店铺\n人物：{cast}\n{body}")

    ref_name = scene("平安：开门。", "平安")
    greeting = scene("△阿禾贴上写着『四季平安』的春联。")
    cast_leak = scene("平安：把门打开。", "平安")
    assert_case("R01 普通词在道具中通过，旧角色出场与署名分别拦截",
                not check_reference_gates(greeting, [ref_name], {}, set())
                and [i["severity"] for i in check_reference_gates(cast_leak, [ref_name], {}, set())] == ["FAIL", "FAIL"])
    explicit = {"source_entities": ["平安"]}
    assert_case("R01 显式禁入词优先；批准角色及保留项可用",
                any(i["code"] == "R01" and i["severity"] == "FAIL"
                    for i in check_reference_gates(greeting, [ref_name], explicit, set()))
                and not check_reference_gates(cast_leak, [ref_name], {**explicit, "characters": ["平安"]}, set())
                and not check_reference_gates(cast_leak, [ref_name], explicit, {"平安"}))

    phrase = "您拨打的电话暂时无法接通"
    line_a = "柜台下面那把铜钥匙昨晚被人调了包"
    line_b = "门槛底下压着的那张收条刚少了一角"

    def copy_hits(target: list[str], original: list[str], retained: set[str] | None = None) -> list[str]:
        tgt = scene("\n".join("阿禾：" + s for s in target))
        ref = scene("\n".join("店主：" + s for s in original), "店主")
        return [i["severity"] for i in check_reference_gates(tgt, [ref], {}, retained or set())]

    assert_case("R02 固定播报通过，单处原句相似只提示",
                copy_hits([phrase], [phrase]) == [] and copy_hits([line_a], [line_a]) == ["WARN"])
    assert_case("R02 同原场同序连续两处独立照搬硬拦，反序/隔行/重复同句只提示",
                copy_hits([line_a, line_b], [line_a, line_b]) == ["WARN", "FAIL"]
                and copy_hits([line_b, line_a], [line_a, line_b]) == ["WARN", "WARN"]
                and copy_hits([line_a, "什么？", line_b], [line_a, line_b]) == ["WARN", "WARN"]
                and copy_hits([line_a, line_a], [line_a, line_a]) == ["WARN", "WARN"])
    assert_case("R02 同行的播报与保留项仅豁免该片段，后续照搬仍计入",
                copy_hits([phrase + line_a, "请留步" + line_b], [phrase + line_a, "请留步" + line_b],
                          {"请留步"}) == ["WARN", "FAIL"])
    assert_case("G01 道具及真实口播可提省略，独立省略说明仍拦截",
                not check_g01_structure(scene("△阿禾圈出合同上“此处省略三行”的批注。\n阿禾：其余同理。"))
                and all(any(i["code"] == "G01" for i in check_g01_structure(scene(marker)))
                        for marker in ("△（此处省略三行）", "阿禾：【省略若干句】", "（以下略）")))
    long_turn = "话" * 65
    for label, body, expected in (
        ("动作打断", f"阿禾：{long_turn}\n△阿禾转身。\n阿禾：{long_turn}", False),
        ("换人接话", f"阿禾：{long_turn}\n阿宝：{long_turn}", False),
        ("同人连说", f"阿禾：{long_turn}\n阿禾：{long_turn}", True),
        ("十五句十六字", "\n".join(["阿禾：" + "话" * 16] * 15), False),
    ):
        cadence, _ = check_dialogue_cadence(scene(body), [])
        assert_case("D01 " + label, any(i["code"] == "D01" for i in cadence) == expected)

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


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="微短剧/漫剧写作批次机检与 Gate 3 落盘核销。"
    )
    parser.add_argument("script", nargs="?", help="待检纯净剧本路径（如 正文/v1/第001-005集.txt）")
    parser.add_argument("--expected-episodes", type=int, help="本批完整集数（1–5）；有 --range 时自动核对起止集")
    parser.add_argument("--ref-start", type=int, help="主案例起始集，默认与目标首集同号；仅用于已确认的偏移")
    parser.add_argument("--aux-ref", action="append", default=[], help="融合辅助案例；参与查重，不计入主案例集数")
    parser.add_argument("--legacy-scenes", action="store_true", help="只复查历史按场交付，绝不据场数推算集数")
    parser.add_argument("--expected-scenes", type=int, help="旧稿预期场数，隐含 --legacy-scenes")
    parser.add_argument(
        "--mode",
        choices=["recreation", "fusion", "imitation", "continuation", "adaptation"],
        default=None,
        help="逐集复刻用 recreation，逐集复刻融合用 fusion；仅借多剧手法沿用主模式，纯原创省略",
    )
    parser.add_argument(
        "--track",
        choices=["strict", "emotion"],
        default=None,
        help="复刻轨道（适用于 recreation / fusion 或 --check-plan）：strict=一比一复刻（骨架与演法级），emotion=情绪复刻（受众回报级）；省略时按写作对应表自动识别，传入则强校验防串轨",
    )
    parser.add_argument("--prev", default=None, help="上一批正文路径（校验跨批编号，并报告上批使用的【动作】【画面】【对话】行标签）")
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        help="参考正文/精拆。逐集复刻或复刻融合仅按顺序传入同一主案例本批完整集；其他模式可重复传入多部参考",
    )
    parser.add_argument("--check-plan", metavar="文件", help="单独检查新版立项方案结构（一比一复刻可加 --track strict 使选题判断可选），仅可搭配 --json / --track")
    parser.add_argument("--plan", default=None, help="创作方案路径（GATE-SPEC 支持角色、参考专名、保留项和可重复的 signature_lines: 标志性原句）")
    parser.add_argument("--mapping", default=None, help="写作对应路径（逐集复刻含复刻融合必传；R05 按轨道核验一比一或情绪对应表及实际落点）")
    parser.add_argument("--retain", action="append", default=[], help="用户明确指定的保留项（可重复传，自动豁免 R01/R02/R03）")

    # Gate 3 handoff verification
    parser.add_argument("--verify-handoff", action="store_true", help="执行 Gate 3 落盘契约核销")
    parser.add_argument("--project", default=None, help="创作项目根目录（配合 --verify-handoff）")
    parser.add_argument("--version", default=None, help="稿件版本号，如 v1（配合 --verify-handoff）")
    parser.add_argument("--range", help="本批集号范围，如 1-5，单集用 1-1；核销必传")

    parser.add_argument("--json", action="store_true", help="输出 JSON 格式报告")
    parser.add_argument("--self-test", action="store_true", help="运行内置回归自测")
    args = parser.parse_args(argv)

    if args.check_plan is not None and any(
        value != parser.get_default(key) for key, value in vars(args).items() if key not in ("check_plan", "json", "track")
    ):
        parser.error("--check-plan 是独立检查，仅可搭配 --json 或 --track。")
    if args.self_test:
        return run_self_test()

    if not args.script and not args.verify_handoff and args.check_plan is None:
        parser.error("请提供待检剧本路径，或指定 --check-plan / --verify-handoff / --self-test。")

    issues: list[dict[str, Any]] = []
    payload: dict[str, Any] = {}
    if args.check_plan is not None:
        path = Path(args.check_plan)
        try:
            issues.extend(check_plan(path.read_text(encoding="utf-8-sig"), track=args.track))
        except (OSError, UnicodeError) as exc:
            print(f"[ERROR] 无法读取立项方案：{path}：{exc}", file=sys.stderr)
            return 2
        payload["plan_path"] = str(path)
        if args.track:
            payload["track"] = args.track

    legacy = args.legacy_scenes or args.expected_scenes is not None
    if legacy and (args.expected_episodes is not None or args.ref_start is not None or args.track is not None):
        parser.error("旧场次复查与分集/轨道参数不能混用。")
    if args.track is not None and args.check_plan is None and args.mode not in ('recreation', 'fusion'):
        parser.error("--track 只适用于逐集复刻（recreation）、逐集复刻融合（fusion）或 --check-plan。")
    if args.ref_start is not None and args.mode not in ('recreation', 'fusion'):
        parser.error("--ref-start 只适用于逐集复刻和融合。")
    if args.ref_start is not None and args.ref_start < 1:
        parser.error("主案例起始集必须为正数。")
    if args.aux_ref and args.mode != 'fusion':
        parser.error("--aux-ref 仅用于 fusion 辅助来源。")
    start, end, expected = None, None, args.expected_episodes
    if legacy and args.range and not args.verify_handoff:
        parser.error("旧场稿的 --range 只用于 --verify-handoff。")
    if args.range and not legacy:
        try:
            start, end = parse_range_arg(args.range)
        except ValueError as exc:
            parser.error(str(exc))
        if expected is not None and expected != end - start + 1:
            parser.error("--range 与 --expected-episodes 不一致。")
        expected = end - start + 1
    if expected is not None and not 1 <= expected <= 5:
        parser.error("每批必须是 1–5 个完整集。")

    prev_parsed = None
    if args.prev:
        prev_path = Path(args.prev)
        if not prev_path.is_file():
            print(f"[ERROR] 上批文件不存在：{prev_path}", file=sys.stderr)
            return 2
        prev_parsed = parse_script_text(prev_path.read_text(encoding="utf-8-sig"), str(prev_path))
        for issue in prev_parsed.issues:
            if "tag" in issue:
                issues.append({**issue, "path": str(prev_path),
                               "message": f"上批 `{prev_path.name}`：{issue['message']}"})

    if args.script:
        script_path = Path(args.script)
        if not script_path.is_file():
            print(f"[ERROR] 剧本文件不存在：{script_path}", file=sys.stderr)
            return 2

        parsed = parse_script_text(script_path.read_text(encoding="utf-8-sig"), str(script_path))

        spec = parse_gate_spec(Path(args.plan)) if args.plan else {"characters": [], "source_entities": [], "retained_terms": []}
        retained = set(spec.get("retained_terms", [])) | {t.strip() for t in args.retain if t.strip()}

        ref_docs: list[ParsedScript] = []
        for rp in args.ref + args.aux_ref:
            rpath = Path(rp)
            if not rpath.is_file():
                print(f"[ERROR] 参考文件不存在：{rpath}", file=sys.stderr)
                return 2
            ref_docs.append(parse_script_text(rpath.read_text(encoding="utf-8-sig"), str(rpath), is_reference=True))

        issues.extend(check_g01_structure(parsed))
        target_rows = episode_stats(parsed) if not legacy else []
        if not legacy:
            named = file_range(script_path, "集")
            if named and start is not None and named != (start, end):
                issues.append(dict(severity="FAIL", code="G02", line=1, message="--range 与正文文件名不符。"))
            if named and start is None:
                start, last = named
                if expected is not None and expected != last - start + 1:
                    issues.append(dict(severity="FAIL", code="G02", line=1, message="预期集数与正文文件名不符。"))
                expected = last - start + 1
        ref_rows = []
        primary = ref_docs[:len(args.ref)]
        paired = not legacy and args.mode in ("recreation", "fusion")
        if legacy:
            issues.extend(check_g02_continuity(parsed, args.expected_scenes, prev_parsed))
        else:
            issues.extend(episode_checks(parsed, expected, start, prev_parsed))
        if paired:
            pair_issues, ref_rows = check_pairs(target_rows, primary, args.ref_start, track=args.track)
            issues.extend(pair_issues)
            if args.mode == "fusion" and not args.aux_ref:
                issues.append(dict(severity="FAIL", code="E01", line=0, message="逐集复刻融合需用 --aux-ref 指明辅助来源。"))
            if not args.mapping:
                issues.append(dict(severity="FAIL", code="R05", line=0, message="逐集复刻（含复刻融合）必须提供 --mapping 写作对应。"))
        issues.extend(check_reference_gates(parsed, ref_docs, spec, retained, is_fusion=args.mode == "fusion"))
        cad_issues, cad_meta = check_dialogue_cadence(parsed, primary)
        issues.extend(cad_issues)

        if args.mapping:
            mapping = Path(args.mapping)
            issues.extend(check_mapping_file(mapping, ref_docs, spec, retained))
            if paired and mapping.is_file():
                issues.extend(check_episode_mapping(mapping, [ep for _, ep in parsed.ep_headers], args.ref_start, track=args.track))

        action_cnt = sum(1 for sc in parsed.scenes for ln in sc.lines if ln.kind == "action")
        dialogue_cnt = sum(1 for sc in parsed.scenes for ln in sc.lines if ln.kind == "dialogue")
        payload["script_stats"] = {
            "path": str(script_path),
            "episodes": len(parsed.ep_headers),
            "scenes": len(parsed.scenes),
            "action_lines": action_cnt,
            "dialogue_lines": dialogue_cnt,
            "cadence": cad_meta,
            "by_episode": target_rows,
            "reference_episodes": ref_rows,
        }
        if args.track:
            payload["script_stats"]["track"] = args.track

    if args.verify_handoff:
        if not args.project or not args.version or not args.range:
            parser.error("--verify-handoff 必须同时提供 --project、--version 和 --range。")
        try:
            h_issues, h_meta = verify_handoff(
                Path(args.project),
                args.version,
                args.range,
                args.mode,
                Path(args.script) if args.script else None,
                previous=prev_parsed, legacy=legacy, ref_start=args.ref_start, track=args.track,
            )
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
        # The handoff range also supplies an expected count for the same script.
        if args.script:
            h_issues = [x for x in h_issues if x not in issues]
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
