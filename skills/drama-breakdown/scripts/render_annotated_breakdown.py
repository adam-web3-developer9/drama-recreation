#!/usr/bin/env python3
"""
Validate and render standardized 5-layer annotated short-drama breakdown scripts.

Supports:
  --check                   Validate 6+7 tag vocabularies, L1-L3 intensities,
                            duplicate adjacent emotion notes, beat `增：` completeness,
                            and clean script line hygiene.
  --export-clean <path>     Strip all `> [...]` annotations and bold highlights to
                            produce a 100% clean industry-standard screenplay.
  --export-skeleton <path>  Strip source dialogue/actions to emit a pure
                            structure/rhythm/emotion/increment skeleton for 1:1 recreation.
  --export-html <path>      Render a printable color-coded HTML page with inline
                            mechanism/emotion bars and right-margin curly-brace beats
                            (only run when the user explicitly requests colored HTML).

Zero external dependencies (Python 3 standard library only).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple


MECHANISM_TAGS = {"冲突", "伏笔", "揭示", "承诺", "兑现", "关系转折"}
EMOTION_TAGS = {"悬念", "压迫", "虐点", "爽点", "甜点", "燃点", "释然"}
INTENSITY_LEVELS = {"L1", "L2", "L3"}
PACING_TYPES = {"蒙太奇段", "回忆段", "过渡段", "快剪段"}

RE_EPISODE = re.compile(r"^##\s+(第[^\s【\[]+集)(?:[【\[]([^】\]]+)[】\]])?\s*$")
RE_SCENE = re.compile(r"^###\s+(.+?)\s*$")
RE_CHARS = re.compile(r"^(?:出场)?人物[：:]\s*(.+?)\s*$")
RE_ANNOT = re.compile(r"^>\s*\[([^\]]+)\]\s*(.*?)\s*$")
RE_DIALOGUE_SPLIT = re.compile(r"^([^：:\s]{1,24}(?:[（(][^）)]{1,24}[）)])?)([：:])(.*)$")
RE_DELTA_SPEECH = re.compile(r"^△.*[说喊问骂哭笑吼叫嘀咕道][：:，,]?\s*[“\"「『]")


@dataclass
class InlineNote:
    kind: str  # "mechanism" | "emotion"
    tags: List[str]
    text: str
    level: str = "L1"
    raw_line: int = 0


@dataclass
class ScriptItem:
    kind: str  # "action" | "subtitle" | "dialogue"
    text: str
    speaker: str = ""
    dialogue: str = ""
    highlighted: bool = False
    line_no: int = 0
    raw_line: int = 0
    notes: List[InlineNote] = field(default_factory=list)


@dataclass
class BeatBlock:
    title: str
    increment: str
    unit: str = ""
    raw_line: int = 0
    implicit: bool = False
    items: List[ScriptItem] = field(default_factory=list)


@dataclass
class SceneBlock:
    header: str
    line_no: int = 0
    raw_line: int = 0
    characters: str = ""
    chars_line_no: int = 0
    camera: str = ""
    function: str = ""
    emotion_level: str = ""
    emotion_raw: str = ""
    pacing_segments: List[Tuple[str, str, int]] = field(default_factory=list)
    beats: List[BeatBlock] = field(default_factory=list)


@dataclass
class EpisodeBlock:
    title: str
    duration: str = ""
    line_no: int = 0
    raw_line: int = 0
    techniques: List[str] = field(default_factory=list)
    scenes: List[SceneBlock] = field(default_factory=list)


@dataclass
class Document:
    title: str = ""
    episodes: List[EpisodeBlock] = field(default_factory=list)
    parse_errors: List[dict] = field(default_factory=list)


def split_tags(raw: str) -> List[str]:
    parts = re.split(r"[、,，+/／\s]+", raw.strip())
    return [p for p in parts if p]


def strip_outer_bold(text: str) -> Tuple[str, bool]:
    s = text.strip()
    if s.startswith("**") and s.endswith("**") and len(s) > 4:
        return s[2:-2].strip(), True
    return s, False


def parse_script_line(raw: str, raw_line: int) -> ScriptItem:
    s = raw.strip()
    unbolded, outer_bold = strip_outer_bold(s)

    if unbolded.startswith("△"):
        return ScriptItem(
            kind="action",
            text=unbolded,
            highlighted=outer_bold,
            raw_line=raw_line,
        )

    if unbolded.startswith("【字幕") and unbolded.endswith("】"):
        return ScriptItem(
            kind="subtitle",
            text=unbolded,
            highlighted=outer_bold,
            raw_line=raw_line,
        )

    m = RE_DIALOGUE_SPLIT.match(unbolded)
    if m:
        speaker = m.group(1).strip()
        colon = m.group(2)
        body_raw = m.group(3).strip()
        body_clean, inner_bold = strip_outer_bold(body_raw)
        highlighted = outer_bold or inner_bold
        clean_full = f"{speaker}{colon}{body_clean}"
        return ScriptItem(
            kind="dialogue",
            text=clean_full,
            speaker=speaker,
            dialogue=body_clean,
            highlighted=highlighted,
            raw_line=raw_line,
        )

    return ScriptItem(
        kind="action",
        text=unbolded,
        highlighted=outer_bold,
        raw_line=raw_line,
    )


def parse_markdown(content: str) -> Document:
    doc = Document()
    current_ep: Optional[EpisodeBlock] = None
    current_scene: Optional[SceneBlock] = None
    current_beat: Optional[BeatBlock] = None
    last_item: Optional[ScriptItem] = None
    ep_line_counter = 0

    def next_line_no() -> int:
        nonlocal ep_line_counter
        ep_line_counter += 1
        return ep_line_counter

    def ensure_episode(raw_line: int) -> EpisodeBlock:
        nonlocal current_ep, ep_line_counter
        if current_ep is None:
            ep_line_counter = 0
            # Keep legacy scenes together without inventing an episode boundary.
            current_ep = EpisodeBlock(title="", line_no=next_line_no(), raw_line=raw_line)
            doc.episodes.append(current_ep)
        return current_ep

    def ensure_scene(raw_line: int) -> SceneBlock:
        nonlocal current_scene
        ep = ensure_episode(raw_line)
        if current_scene is None:
            current_scene = SceneBlock(header="未命名场次", line_no=next_line_no(), raw_line=raw_line)
            ep.scenes.append(current_scene)
        return current_scene

    def ensure_beat(raw_line: int) -> BeatBlock:
        nonlocal current_beat
        sc = ensure_scene(raw_line)
        if current_beat is None:
            current_beat = BeatBlock(title="", increment="", unit="", raw_line=raw_line, implicit=True)
            sc.beats.append(current_beat)
        return current_beat

    for idx, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped == "---":
            continue

        if stripped.startswith("# ") and not stripped.startswith("## "):
            if not doc.title:
                doc.title = stripped[2:].strip()
            continue

        m_ep = RE_EPISODE.match(stripped)
        if m_ep:
            ep_line_counter = 0
            ep_title = m_ep.group(1).strip()
            ep_dur = (m_ep.group(2) or "").strip()
            current_ep = EpisodeBlock(title=ep_title, duration=ep_dur, line_no=next_line_no(), raw_line=idx)
            doc.episodes.append(current_ep)
            current_scene = None
            current_beat = None
            last_item = None
            continue

        m_sc = RE_SCENE.match(stripped)
        if m_sc:
            ep = ensure_episode(idx)
            current_scene = SceneBlock(header=m_sc.group(1).strip(), line_no=next_line_no(), raw_line=idx)
            ep.scenes.append(current_scene)
            current_beat = None
            last_item = None
            continue

        m_ch = RE_CHARS.match(stripped)
        if m_ch and current_scene is not None and not current_scene.beats:
            current_scene.characters = m_ch.group(1).strip()
            current_scene.chars_line_no = next_line_no()
            continue

        if stripped.startswith(">"):
            m_an = RE_ANNOT.match(stripped)
            if not m_an:
                doc.parse_errors.append({
                    "severity": "FAIL",
                    "line": idx,
                    "rule": "annotation_syntax",
                    "message": f"无法解析的批注行（应使用 `> [类型] 内容`）：{stripped}",
                })
                continue

            head = m_an.group(1).strip()
            body = m_an.group(2).strip()
            head_parts = [p.strip() for p in re.split(r"[|｜]", head)]
            tag_type = head_parts[0]

            if tag_type == "技法":
                ep = ensure_episode(idx)
                ep.techniques.extend(split_tags(body))
                continue

            if tag_type == "镜头语言":
                sc = ensure_scene(idx)
                sc.camera = body
                continue

            if tag_type == "场功能":
                sc = ensure_scene(idx)
                sc.function = body
                continue

            if tag_type == "场情绪":
                sc = ensure_scene(idx)
                level = head_parts[1].upper() if len(head_parts) > 1 else ""
                sc.emotion_level = level
                sc.emotion_raw = body
                continue

            if tag_type == "节奏段":
                sc = ensure_scene(idx)
                seg_type = head_parts[1] if len(head_parts) > 1 else "节奏段"
                sc.pacing_segments.append((seg_type, body, next_line_no()))
                continue

            if tag_type == "节拍":
                sc = ensure_scene(idx)
                parts = [p.strip() for p in re.split(r"[|｜]", body)]
                b_title = parts[0] if len(parts) >= 1 else ""
                b_inc = parts[1] if len(parts) >= 2 else ""
                b_unit = parts[2] if len(parts) >= 3 else ""
                current_beat = BeatBlock(
                    title=b_title,
                    increment=b_inc,
                    unit=b_unit,
                    raw_line=idx,
                    implicit=False,
                )
                sc.beats.append(current_beat)
                last_item = None
                continue

            if tag_type == "节拍结束":
                current_beat = None
                last_item = None
                continue

            if tag_type == "机制":
                tags = split_tags(head_parts[1]) if len(head_parts) > 1 else []
                note = InlineNote(kind="mechanism", tags=tags, text=body, raw_line=idx)
                if last_item is not None:
                    last_item.notes.append(note)
                else:
                    doc.parse_errors.append({
                        "severity": "FAIL",
                        "line": idx,
                        "rule": "orphan_inline_note",
                        "message": "行内 `[机制]` 批注前方没有对应的剧本台词或动作行。",
                    })
                continue

            if tag_type == "看点":
                if len(head_parts) >= 3:
                    level = head_parts[1].upper()
                    tags = split_tags(head_parts[2])
                elif len(head_parts) == 2:
                    level = ""
                    tags = split_tags(head_parts[1])
                else:
                    level = ""
                    tags = []
                note = InlineNote(kind="emotion", tags=tags, text=body, level=level, raw_line=idx)
                if last_item is not None:
                    last_item.notes.append(note)
                else:
                    doc.parse_errors.append({
                        "severity": "FAIL",
                        "line": idx,
                        "rule": "orphan_inline_note",
                        "message": "行内 `[看点]` 批注前方没有对应的剧本台词或动作行。",
                    })
                continue

            doc.parse_errors.append({
                "severity": "FAIL",
                "line": idx,
                "rule": "unknown_annotation_type",
                "message": f"未知批注类型 `[{head}]`，请使用规范定义的标签头。",
            })
            continue

        # Objective script line
        beat = ensure_beat(idx)
        item = parse_script_line(stripped, idx)
        item.line_no = next_line_no()
        beat.items.append(item)
        last_item = item

    return doc


def validate_document(doc: Document) -> Tuple[List[dict], dict]:
    issues: List[dict] = list(doc.parse_errors)
    stats = {
        "episodes": sum(bool(ep.title) for ep in doc.episodes),
        "scenes": 0,
        "explicit_beats": 0,
        "script_lines": 0,
        "mechanism_notes": 0,
        "emotion_notes": 0,
    }

    if not doc.episodes:
        issues.append({
            "severity": "FAIL",
            "line": 1,
            "rule": "missing_episode",
            "message": "未识别到任何集头（格式应为 `## 第1集【1min54s】` 或 `## 第1集【时长未取得】`）。",
        })

    seen_episodes = set()
    for ep in doc.episodes:
        number = re.fullmatch(r"第(\d+)集", ep.title)
        key = int(number[1]) if number else ep.title
        if ep.title and (key in seen_episodes or key == 0):
            issues.append(dict(severity="FAIL", line=ep.raw_line, rule="invalid_episode",
                               message=f"{ep.title} 集号重复或无效，同集片段请先按原序归并。"))
        seen_episodes.add(key)
        if not ep.scenes:
            issues.append(dict(severity="FAIL", line=ep.raw_line, rule="empty_episode",
                               message=f"{ep.title} 缺少场次与还原正文。"))
        if not ep.title:
            issues.append({
                "severity": "WARN",
                "line": ep.raw_line,
                "rule": "unassigned_scenes",
                "message": "未找到对应集头，保留原场次，不计入集数。请核实分集依据。",
            })
        elif not ep.techniques:
            issues.append({
                "severity": "WARN",
                "line": ep.raw_line,
                "rule": "missing_technique",
                "message": f"{ep.title} 缺少集级核心技法标签（`> [技法] ...`）。",
            })
        if ep.title and not ep.duration:
            issues.append({
                "severity": "WARN",
                "line": ep.raw_line,
                "rule": "missing_duration",
                "message": f"{ep.title} 未标注时长（无真实视频时长时应明确写 `【时长未取得】`）。",
            })

        for sc in ep.scenes:
            stats["scenes"] += 1
            scene_id = re.match(r"(\d+)\s*[-－—]\s*\d+", sc.header)
            if number and scene_id and int(scene_id[1]) != key:
                issues.append(dict(severity="FAIL", line=sc.raw_line, rule="wrong_episode",
                                   message=f"{ep.title} 与场头 `{sc.header}` 的集号不符。"))
            if not any(beat.items for beat in sc.beats):
                issues.append(dict(severity="FAIL", line=sc.raw_line, rule="empty_scene",
                                   message=f"场次 `{sc.header}` 缺少还原正文。"))
            if not sc.camera:
                issues.append({
                    "severity": "WARN",
                    "line": sc.raw_line,
                    "rule": "missing_camera",
                    "message": f"场次 `{sc.header}` 缺少 `> [镜头语言]`（纯文本来源可写 `纯文本来源，未取得成片镜头`）。",
                })
            if not sc.function:
                issues.append({
                    "severity": "FAIL",
                    "line": sc.raw_line,
                    "rule": "missing_scene_function",
                    "message": f"场次 `{sc.header}` 缺少 `> [场功能]`。",
                })
            if not sc.emotion_raw:
                issues.append({
                    "severity": "FAIL",
                    "line": sc.raw_line,
                    "rule": "missing_scene_emotion",
                    "message": f"场次 `{sc.header}` 缺少 `> [场情绪|L1/L2/L3]`。",
                })
            elif sc.emotion_level not in INTENSITY_LEVELS:
                issues.append({
                    "severity": "FAIL",
                    "line": sc.raw_line,
                    "rule": "invalid_scene_intensity",
                    "message": f"场次 `{sc.header}` 的场情绪烈度 `{sc.emotion_level}` 非法，必须为 L1 / L2 / L3。",
                })

            for seg_type, _, _ in sc.pacing_segments:
                if seg_type not in PACING_TYPES:
                    issues.append({
                        "severity": "WARN",
                        "line": sc.raw_line,
                        "rule": "unusual_pacing_type",
                        "message": f"场次 `{sc.header}` 节奏段类型 `{seg_type}` 不在常用集合（{', '.join(sorted(PACING_TYPES))}）中。",
                    })

            explicit_beats_in_scene = [b for b in sc.beats if not b.implicit]
            if not explicit_beats_in_scene:
                issues.append({
                    "severity": "WARN",
                    "line": sc.raw_line,
                    "rule": "missing_beats",
                    "message": f"场次 `{sc.header}` 缺少显式微节拍（`> [节拍] 标题 | 增：...`）。",
                })

            prev_emotion_text: Optional[str] = None
            prev_emotion_line: int = 0

            for beat in sc.beats:
                if not beat.implicit:
                    stats["explicit_beats"] += 1
                    inc_match = re.match(r"^增[：:]\s*(.+)$", beat.increment)
                    if not inc_match or not inc_match.group(1).strip():
                        issues.append({
                            "severity": "FAIL",
                            "line": beat.raw_line,
                            "rule": "missing_beat_increment",
                            "message": f"节拍 `{beat.title}` 缺少有效的 `增：` 信息增量说明。",
                        })
                    if len(beat.items) > 10:
                        issues.append({
                            "severity": "WARN",
                            "line": beat.raw_line,
                            "rule": "low_increment_density",
                            "message": f"节拍 `{beat.title}` 包含 {len(beat.items)} 行正文却未拆分新节拍，疑似信息增量密度偏低或含注水段。",
                        })

                for item in beat.items:
                    stats["script_lines"] += 1
                    if item.kind == "action" and RE_DELTA_SPEECH.match(item.text):
                        issues.append({
                            "severity": "FAIL",
                            "line": item.raw_line,
                            "rule": "dialogue_in_action",
                            "message": f"`△` 画面动作行疑似混入人物口播台词，请拆为独立发言行：{item.text}",
                        })

                    for note in item.notes:
                        if note.kind == "mechanism":
                            stats["mechanism_notes"] += 1
                            if not note.tags:
                                issues.append({
                                    "severity": "FAIL",
                                    "line": note.raw_line,
                                    "rule": "empty_mechanism_tag",
                                    "message": "`[机制]` 批注未指定主标签。",
                                })
                            for t in note.tags:
                                if t not in MECHANISM_TAGS:
                                    issues.append({
                                        "severity": "FAIL",
                                        "line": note.raw_line,
                                        "rule": "invalid_mechanism_tag",
                                        "message": f"非法机制标签 `{t}`（仅允许：{'、'.join(sorted(MECHANISM_TAGS))}）。",
                                    })
                            if not note.text:
                                issues.append({
                                    "severity": "FAIL",
                                    "line": note.raw_line,
                                    "rule": "empty_note_text",
                                    "message": "`[机制]` 批注缺少具体说明。",
                                })
                        elif note.kind == "emotion":
                            stats["emotion_notes"] += 1
                            if note.level not in INTENSITY_LEVELS:
                                issues.append({
                                    "severity": "FAIL",
                                    "line": note.raw_line,
                                    "rule": "invalid_emotion_intensity",
                                    "message": f"`[看点]` 烈度 `{note.level}` 非法，必须为 L1 / L2 / L3（格式：`> [看点|L2|压迫] 说明`）。",
                                })
                            if not note.tags:
                                issues.append({
                                    "severity": "FAIL",
                                    "line": note.raw_line,
                                    "rule": "empty_emotion_tag",
                                    "message": "`[看点]` 批注未指定情绪标签。",
                                })
                            for t in note.tags:
                                if t not in EMOTION_TAGS:
                                    issues.append({
                                        "severity": "FAIL",
                                        "line": note.raw_line,
                                        "rule": "invalid_emotion_tag",
                                        "message": f"非法看点标签 `{t}`（仅允许：{'、'.join(sorted(EMOTION_TAGS))}）。",
                                    })
                            if not note.text:
                                issues.append({
                                    "severity": "FAIL",
                                    "line": note.raw_line,
                                    "rule": "empty_note_text",
                                    "message": "`[看点]` 批注缺少具体说明。",
                                })
                            elif prev_emotion_text is not None and note.text == prev_emotion_text:
                                issues.append({
                                    "severity": "FAIL",
                                    "line": note.raw_line,
                                    "rule": "duplicate_adjacent_emotion",
                                    "message": f"与第 {prev_emotion_line} 行存在完全重复的 `[看点]` 说明，违反去重铁律（请合并落点或写出新增情绪推进）：{note.text}",
                                })
                            if note.text:
                                prev_emotion_text = note.text
                                prev_emotion_line = note.raw_line

    return issues, stats


def export_clean_script(doc: Document) -> str:
    out: List[str] = []
    for ep_idx, ep in enumerate(doc.episodes):
        if ep_idx > 0:
            out.append("")
        if ep.title:
            out.append(ep.title)
        for sc in ep.scenes:
            out.append("")
            out.append(sc.header)
            if sc.characters:
                out.append(f"人物：{sc.characters}")
            for beat in sc.beats:
                for item in beat.items:
                    out.append(item.text)
    return "\n".join(out).strip() + "\n"


def export_skeleton(doc: Document) -> str:
    out: List[str] = []
    title = doc.title or "爆款骨架摘要"
    out.append(f"# {title} · 去壳爆款骨架摘要")
    out.append("")
    out.append("> 说明：本文件已剥离原剧具体台词、动作与表皮细节，仅保留结构顺序、剧作机制、情绪烈度波形与微节拍信息增量，供一比一复刻“剥皮抽骨”及跨剧节奏校准使用。")

    for ep in doc.episodes:
        dur = f"【{ep.duration}】" if ep.duration else ""
        tech = f" ｜ 核心技法：{'、'.join(ep.techniques)}" if ep.techniques else ""
        out.append("")
        out.append(f"## {ep.title or '未分集'}{dur}{tech}")

        mech_counts: dict[str, int] = {}
        emo_counts: dict[str, int] = {}
        intensity_wave: List[str] = []
        total_beats = 0

        for sc in ep.scenes:
            sc_id = sc.header.split()[0] if sc.header.split() else sc.header
            lvl = sc.emotion_level or "L?"
            intensity_wave.append(f"{sc_id}({lvl})")
            out.append("")
            out.append(f"### {sc_id} · {sc.function or '未标场功能'}")
            out.append(f"- **场级情绪**：`{lvl}` {sc.emotion_raw or '未标'}")
            for seg_type, seg_body, _ in sc.pacing_segments:
                out.append(f"- **特殊节奏段**：`{seg_type}` {seg_body}")

            beat_idx = 0
            for beat in sc.beats:
                if not beat.implicit:
                    beat_idx += 1
                    total_beats += 1
                events: List[str] = []
                for item in beat.items:
                    for note in item.notes:
                        if note.kind == "mechanism":
                            for t in note.tags:
                                mech_counts[t] = mech_counts.get(t, 0) + 1
                            events.append(f"  - 机制：[{'、'.join(note.tags)}] {note.text}")
                        elif note.kind == "emotion":
                            for t in note.tags:
                                emo_counts[t] = emo_counts.get(t, 0) + 1
                            events.append(f"  - 看点：[{note.level}|{'、'.join(note.tags)}] {note.text}")

                if not beat.implicit:
                    unit_suffix = f"（单元：{beat.unit}）" if beat.unit else ""
                    out.append(f"- **拍{beat_idx} · {beat.title}**{unit_suffix}：{beat.increment}")
                else:
                    if events:
                        out.append("- **未分拍段**：")
                out.extend(events)

        out.append("")
        out.append(f"**{'本集' if ep.title else '未分集'}骨架汇总**：共 {len(ep.scenes)} 场 / {total_beats} 个显式微节拍；烈度波形：`{' → '.join(intensity_wave)}`")
        if mech_counts:
            mech_summary = "、".join(f"{k}×{v}" for k, v in sorted(mech_counts.items(), key=lambda x: -x[1]))
            out.append(f"- 机制分布：{mech_summary}")
        if emo_counts:
            emo_summary = "、".join(f"{k}×{v}" for k, v in sorted(emo_counts.items(), key=lambda x: -x[1]))
            out.append(f"- 看点分布：{emo_summary}")

    return "\n".join(out).strip() + "\n"


def level_css_class(level: str) -> str:
    lvl = (level or "L1").upper()
    if lvl == "L3":
        return "lvl-l3"
    if lvl == "L2":
        return "lvl-l2"
    return "lvl-l1"


def export_html(doc: Document) -> str:
    e = html.escape
    page_title = doc.title or "短剧精拆批注剧本"

    body_parts: List[str] = []

    if doc.title:
        body_parts.append(
            f'<header class="doc-cover"><div class="cover-main"><span>{e(doc.title)}</span></div></header>'
        )

    for ep in doc.episodes:
        dur_html = f"【{e(ep.duration)}】" if ep.duration else ""
        tech_html = ""
        if ep.techniques:
            pills = "".join(f'<span class="tech-pill">{e(t)}</span>' for t in ep.techniques)
            tech_html = f'<div class="tech-wrap">{pills}</div>'

        body_parts.append('<section class="episode">')
        body_parts.append(
            f'<div class="ep-header">'
            f'  <div class="ep-title-row"><span class="ln">{ep.line_no}</span><h1>{e(ep.title) or "未分集"}{dur_html}</h1></div>'
            f'  {tech_html}'
            f'</div>'
        )

        for sc in ep.scenes:
            body_parts.append('<div class="scene">')
            body_parts.append(
                f'<div class="scene-head"><span class="ln">{sc.line_no}</span>'
                f'<span class="scene-title">{e(sc.header)}</span></div>'
            )
            if sc.characters:
                body_parts.append(
                    f'<div class="scene-chars"><span class="ln">{sc.chars_line_no}</span>'
                    f'<span>出场人物：{e(sc.characters)}</span></div>'
                )

            body_parts.append('<div class="scene-meta-stack">')
            if sc.camera:
                body_parts.append(
                    f'<div class="meta-bar bar-camera"><span>【镜头语言：{e(sc.camera)}】</span></div>'
                )
            if sc.function:
                body_parts.append(
                    f'<div class="meta-bar bar-func"><span>【{e(sc.function)}】</span></div>'
                )
            if sc.emotion_raw:
                cls = level_css_class(sc.emotion_level)
                body_parts.append(
                    f'<div class="meta-bar bar-emo {cls}"><span>【情绪：{e(sc.emotion_raw)}】</span></div>'
                )
            body_parts.append("</div>")

            for seg_type, seg_body, seg_ln in sc.pacing_segments:
                body_parts.append(
                    f'<div class="pacing-row"><span class="ln">{seg_ln}</span>'
                    f'<span class="pacing-text">{e(seg_type)}：{e(seg_body)}</span></div>'
                )

            for beat in sc.beats:
                if not beat.items:
                    continue
                body_parts.append('<div class="beat-grid">')
                body_parts.append('<div class="beat-left">')
                for item in beat.items:
                    if item.kind == "dialogue":
                        sp = e(item.speaker)
                        dl = e(item.dialogue)
                        if item.highlighted:
                            line_html = f'<span class="speaker">{sp}：</span><span class="dlg-key">{dl}</span>'
                        else:
                            line_html = f'<span class="speaker">{sp}：</span><span class="dlg-norm">{dl}</span>'
                    elif item.kind == "subtitle":
                        line_html = f'<span class="subtitle-line">{e(item.text)}</span>'
                    else:
                        line_html = f'<span class="action-line">{e(item.text)}</span>'

                    body_parts.append(
                        f'<div class="script-row"><span class="ln">{item.line_no}</span>'
                        f'<div class="script-text">{line_html}</div></div>'
                    )

                    for note in item.notes:
                        tag_str = "、".join(note.tags)
                        if note.kind == "mechanism":
                            body_parts.append(
                                f'<div class="inline-note note-mech">'
                                f'<span>【{e(tag_str)}｜{e(note.text)}】</span></div>'
                            )
                        else:
                            cls = level_css_class(note.level)
                            body_parts.append(
                                f'<div class="inline-note note-emo {cls}">'
                                f'<span>【{e(tag_str)}｜{e(note.text)}】</span></div>'
                            )

                body_parts.append("</div>")  # .beat-left

                if not beat.implicit:
                    parts_txt = [beat.title]
                    if beat.increment:
                        parts_txt.append(beat.increment)
                    if beat.unit:
                        parts_txt.append(beat.unit)
                    beat_label = "｜".join(p for p in parts_txt if p)
                    brace_svg = (
                        '<svg class="curly-brace" viewBox="0 0 18 100" preserveAspectRatio="none" aria-hidden="true">'
                        '<path d="M1,1 C11,1 10,9 10,20 L10,42 C10,48 13,50 17,50 C13,50 10,52 10,58 L10,80 C10,91 11,99 1,99" '
                        'fill="none" stroke="#2c6e63" stroke-width="1.6" vector-effect="non-scaling-stroke"/>'
                        '</svg>'
                    )
                    body_parts.append(
                        f'<aside class="beat-right">'
                        f'  {brace_svg}'
                        f'  <div class="beat-card">{e(beat_label)}</div>'
                        f'</aside>'
                    )
                else:
                    body_parts.append('<aside class="beat-right beat-empty"></aside>')

                body_parts.append("</div>")  # .beat-grid

            body_parts.append("</div>")  # .scene

        body_parts.append("</section>")

    content_html = "\n".join(body_parts)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{e(page_title)}</title>
<style>
  :root {{
    --bg-canvas: #f3f4f6;
    --bg-paper: #ffffff;
    --ink: #1f2328;
    --ink-muted: #7a828e;
    --purple-key: #7a1fa2;
    --camera-bg: #ebedf0;
    --func-bg: #a9d18e;
    --mech-bg: #9bc2e6;
    --l1-bg: #ffe699;
    --l2-bg: #f4b183;
    --l3-bg: #f28b82;
    --beat-bg: #e7f3ef;
    --beat-ink: #1f5349;
    --beat-rule: #c5ded7;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px 16px 48px;
    background: var(--bg-canvas);
    color: var(--ink);
    font-family: "Songti SC", "SimSun", "Noto Serif SC", "PingFang SC", "Microsoft YaHei", serif;
    font-size: 15px;
    line-height: 1.75;
  }}
  .toolbar {{
    max-width: 960px;
    margin: 0 auto 16px;
    display: flex;
    gap: 10px;
    align-items: center;
    justify-content: flex-end;
    font-family: "PingFang SC", "Microsoft YaHei", sans-serif;
    font-size: 13px;
  }}
  .toolbar button {{
    border: 1px solid #d0d7de;
    background: #fff;
    color: #24292f;
    padding: 6px 14px;
    border-radius: 6px;
    cursor: pointer;
  }}
  .toolbar button:hover {{ background: #f6f8fa; }}
  .paper {{
    max-width: 960px;
    margin: 0 auto;
    background: var(--bg-paper);
    padding: 44px 48px 56px;
    box-shadow: 0 4px 20px rgba(0, 0, 0, 0.08);
    border-radius: 4px;
  }}
  .doc-cover {{
    text-align: center;
    margin-bottom: 30px;
  }}
  .cover-main span {{
    display: inline-block;
    background: #fff100;
    padding: 4px 16px;
    font-size: 28px;
    font-weight: 800;
    line-height: 1.45;
  }}
  .episode {{
    margin-bottom: 42px;
  }}
  .ep-header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    margin: 12px 0 22px;
    padding-bottom: 6px;
  }}
  .ep-title-row {{
    display: flex;
    align-items: baseline;
    gap: 12px;
  }}
  .ep-title-row h1 {{
    margin: 0;
    font-size: 23px;
    font-weight: 800;
  }}
  .tech-wrap {{
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
  }}
  .tech-pill {{
    border: 2px solid #222;
    border-radius: 999px;
    padding: 4px 18px;
    font-size: 18px;
    font-weight: 700;
    white-space: nowrap;
  }}
  .scene {{
    margin-bottom: 28px;
  }}
  .scene-head, .scene-chars, .pacing-row, .script-row {{
    display: flex;
    align-items: baseline;
    gap: 12px;
  }}
  .ln {{
    width: 28px;
    flex: 0 0 28px;
    text-align: right;
    color: var(--ink-muted);
    font-size: 12px;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    user-select: none;
  }}
  .scene-title {{
    font-weight: 800;
    font-size: 16px;
  }}
  .scene-chars {{
    margin-top: 2px;
    font-weight: 700;
  }}
  .scene-meta-stack {{
    margin: 6px 0 10px 40px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }}
  .meta-bar span, .inline-note span {{
    display: inline;
    padding: 2px 6px;
    box-decoration-break: clone;
    -webkit-box-decoration-break: clone;
    border-radius: 2px;
  }}
  .bar-camera span {{ background: var(--camera-bg); color: #333; }}
  .bar-func span {{ background: var(--func-bg); color: #1a3310; font-weight: 700; }}
  .bar-emo.lvl-l1 span, .note-emo.lvl-l1 span {{ background: var(--l1-bg); color: #3b2d00; }}
  .bar-emo.lvl-l2 span, .note-emo.lvl-l2 span {{ background: var(--l2-bg); color: #3d1d05; }}
  .bar-emo.lvl-l3 span, .note-emo.lvl-l3 span {{ background: var(--l3-bg); color: #3f0909; font-weight: 700; }}
  .note-mech span {{ background: var(--mech-bg); color: #102a43; }}
  .pacing-row {{
    margin: 4px 0 8px;
    color: #444;
    font-size: 14px;
  }}
  .beat-grid {{
    display: grid;
    grid-template-columns: minmax(0, 1fr) 210px;
    gap: 8px;
    margin-bottom: 10px;
    align-items: stretch;
  }}
  .beat-left {{
    min-width: 0;
  }}
  .script-row {{
    margin: 3px 0;
  }}
  .script-text {{
    flex: 1;
    min-width: 0;
  }}
  .dlg-key {{
    color: var(--purple-key);
    font-weight: 700;
  }}
  .subtitle-line {{
    font-weight: 700;
  }}
  .inline-note {{
    margin: 3px 0 5px 40px;
    font-size: 14px;
    line-height: 1.65;
  }}
  .beat-right {{
    display: flex;
    align-items: center;
    gap: 6px;
    border-top: 1px solid var(--beat-rule);
    border-bottom: 1px solid var(--beat-rule);
    padding: 4px 0;
  }}
  .beat-right.beat-empty {{
    border: none;
  }}
  .curly-brace {{
    width: 16px;
    height: 100%;
    min-height: 36px;
    flex: 0 0 16px;
  }}
  .beat-card {{
    background: var(--beat-bg);
    color: var(--beat-ink);
    padding: 6px 8px;
    border-radius: 3px;
    font-size: 12.5px;
    line-height: 1.5;
    font-family: "PingFang SC", "Microsoft YaHei", sans-serif;
    width: 100%;
  }}
  body.clean-mode .scene-meta-stack,
  body.clean-mode .inline-note,
  body.clean-mode .beat-right,
  body.clean-mode .tech-wrap {{
    display: none;
  }}
  body.clean-mode .beat-grid {{
    grid-template-columns: 1fr;
  }}
  body.clean-mode .dlg-key {{
    color: inherit;
    font-weight: 400;
  }}
  @media print {{
    body {{
      background: #fff;
      padding: 0;
      font-size: 13px;
    }}
    .toolbar {{ display: none; }}
    .paper {{
      box-shadow: none;
      max-width: 100%;
      padding: 12mm 10mm;
    }}
    .beat-grid {{
      break-inside: avoid;
    }}
    .meta-bar span, .inline-note span, .beat-card, .cover-main span {{
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
  }}
</style>
</head>
<body>
<div class="toolbar">
  <button type="button" onclick="document.body.classList.toggle('clean-mode')">切换纯净剧本 / 精拆批注</button>
  <button type="button" onclick="window.print()">打印 / 导出 PDF</button>
</div>
<main class="paper">
{content_html}
</main>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="校验并派生五层精拆批注剧本（纯净剧本 / 去壳骨架 / 彩色 HTML）。"
    )
    parser.add_argument("input", help="输入的精拆批注 Markdown 文件路径")
    parser.add_argument("--check", action="store_true", help="运行结构、标签词库与去重机检")
    parser.add_argument("--export-clean", metavar="PATH", help="剥离全部批注并导出纯净行业标准剧本")
    parser.add_argument("--export-skeleton", metavar="PATH", help="导出剥离原剧台词后的纯爆款骨架摘要")
    parser.add_argument("--export-html", metavar="PATH", help="导出彩色色块 + 右侧大括号节拍栏 HTML（按需使用）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出校验结果")
    args = parser.parse_args()

    in_path = Path(args.input)
    if not in_path.is_file():
        print(f"ERROR: 输入文件不存在：{in_path}", file=sys.stderr)
        return 2

    content = in_path.read_text(encoding="utf-8")
    doc = parse_markdown(content)

    exit_code = 0

    if args.check or not (args.export_clean or args.export_skeleton or args.export_html):
        issues, stats = validate_document(doc)
        fails = [i for i in issues if i["severity"] == "FAIL"]
        warns = [i for i in issues if i["severity"] == "WARN"]
        if fails:
            exit_code = 1

        if args.json:
            payload = {
                "input": str(in_path),
                "status": "FAIL" if fails else ("WARN" if warns else "PASS"),
                "stats": stats,
                "fail_count": len(fails),
                "warn_count": len(warns),
                "issues": issues,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            status = "FAIL" if fails else ("WARN" if warns else "PASS")
            print(
                f"[{status}] {in_path.name} | 集数={stats['episodes']} 场数={stats['scenes']} "
                f"显式微节拍={stats['explicit_beats']} 正文行={stats['script_lines']} "
                f"机制标注={stats['mechanism_notes']} 看点标注={stats['emotion_notes']} "
                f"| FAIL={len(fails)} WARN={len(warns)}"
            )
            for item in issues:
                print(f"  - [{item['severity']}] L{item['line']} ({item['rule']}): {item['message']}")

    if args.export_clean:
        out_clean = Path(args.export_clean)
        out_clean.parent.mkdir(parents=True, exist_ok=True)
        out_clean.write_text(export_clean_script(doc), encoding="utf-8")
        if not args.json:
            print(f"已导出纯净剧本：{out_clean}")

    if args.export_skeleton:
        out_skel = Path(args.export_skeleton)
        out_skel.parent.mkdir(parents=True, exist_ok=True)
        out_skel.write_text(export_skeleton(doc), encoding="utf-8")
        if not args.json:
            print(f"已导出去壳骨架：{out_skel}")

    if args.export_html:
        out_html = Path(args.export_html)
        out_html.parent.mkdir(parents=True, exist_ok=True)
        out_html.write_text(export_html(doc), encoding="utf-8")
        if not args.json:
            print(f"已导出彩色 HTML：{out_html}")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
