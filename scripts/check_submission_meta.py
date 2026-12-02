#!/usr/bin/env python3
"""Zero-dependency validator for short-drama submission metadata (剧壳四件套).

Validates:
1. 短剧名称 (titles)
2. 短剧别名 (aliases): 4-6 chars INCLUDING punctuation
3. 短剧简介 (synopses): 100-200 chars INCLUDING punctuation, must contain protagonist names
4. 一句话推荐 (taglines): <= 12 chars INCLUDING punctuation

Reads its compliance lexicon directly from references/title-compliance.md
so updating the markdown blacklist automatically updates validation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

DEFAULT_LEXICON_PATH = Path(__file__).resolve().parent.parent / "references" / "title-compliance.md"

# Patterns for title & alias structural/punctuation checks
HOMOGENEOUS_AFTER_RE = re.compile(r"^.{1,20}后[，,：:\s]")
XU_VARIANT_RE = re.compile(r"[\u4e00-\u9fff]婿")
SHAO_VARIANT_RE = re.compile(r"[\u4e00-\u9fff]少")
SAFE_SHAO_WORDS = {
    "年少", "老少", "多少", "不少", "稀少", "缺少", "极少", "至少",
    "很少", "较少", "微少", "鲜少", "减少", "缩小", "至少", "变少",
    "更少", "太少", "过少", "偏少", "最", "少",
}
SAFE_SHAO_FOLLOW = ("年", "女", "数", "侠", "许", "量", "见", "有", "壮", "帅", "校", "将", "尉", "卿", "保", "傅", "师")
CHONG_VARIANT_RE = re.compile(r"宠[\u4e00-\u9fff]")

TITLE_FORBIDDEN_SYMBOLS_RE = re.compile(r"[《》【】★☆◎#￥$%&*@~^|\\/<>\[\]{}()（）_=+]")
TITLE_EMOTION_PUNCT_RE = re.compile(r"[！!？?]")
BODY_FORBIDDEN_SYMBOLS_RE = re.compile(r"[★☆◎#￥$%&*@~^|\\/<>\[\]{}_=+]")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def normalize_text(text: str) -> str:
    """Strip outer whitespace and collapse newlines (matching platform form counting)."""
    return re.sub(r"[\r\n]+", "", text.strip())


def count_chars_with_punct(text: str) -> int:
    return len(normalize_text(text))


def count_cjk_chars(text: str) -> int:
    return len(CJK_RE.findall(text))


def parse_lexicon_block(md_text: str, block_name: str) -> list[tuple[str, str]]:
    """Parse <!-- LEXICON:NAME_START --> ... <!-- LEXICON:NAME_END --> into (category, term) pairs."""
    start_tag = f"<!-- LEXICON:{block_name}_START -->"
    end_tag = f"<!-- LEXICON:{block_name}_END -->"
    start_idx = md_text.find(start_tag)
    end_idx = md_text.find(end_tag)
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        raise ValueError(f"Missing or malformed lexicon block: {block_name}")

    block = md_text[start_idx + len(start_tag) : end_idx]
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line.startswith("- "):
            continue
        body = line[2:].strip()
        if "：" in body:
            category, rest = body.split("：", 1)
        elif ":" in body:
            category, rest = body.split(":", 1)
        else:
            category, rest = block_name, body
        category = category.strip()
        for token in re.split(r"[、,，]+", rest):
            term = token.strip()
            if term and term not in seen:
                seen.add(term)
                entries.append((category, term))
    return entries


def load_lexicon(path: Path) -> dict[str, list[tuple[str, str]]]:
    if not path.exists():
        raise FileNotFoundError(f"Lexicon file not found: {path}")
    md_text = path.read_text(encoding="utf-8")
    return {
        "hard_all": parse_lexicon_block(md_text, "HARD_ALL"),
        "title_colloquial_hard": parse_lexicon_block(md_text, "TITLE_COLLOQUIAL_HARD"),
        "title_hard_body_warn": parse_lexicon_block(md_text, "TITLE_HARD_BODY_WARN"),
        "warn_all": parse_lexicon_block(md_text, "WARN_ALL"),
        "title_only_warn": parse_lexicon_block(md_text, "TITLE_ONLY_WARN"),
    }


def find_term_matches(
    text: str,
    entries: list[tuple[str, str]],
    covered_spans: list[tuple[int, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[int, int]]]:
    """Find literal occurrences of lexicon terms, optionally skipping spans already covered."""
    hits: list[dict[str, Any]] = []
    new_spans: list[tuple[int, int]] = []
    covered = covered_spans or []

    # Sort longer terms first so compound terms match before shorter fragments
    for category, term in sorted(entries, key=lambda x: len(x[1]), reverse=True):
        start = 0
        matched_here = False
        while True:
            pos = text.find(term, start)
            if pos == -1:
                break
            span = (pos, pos + len(term))
            is_covered = any(c_start <= span[0] and span[1] <= c_end for c_start, c_end in covered)
            if not is_covered:
                new_spans.append(span)
                matched_here = True
            start = pos + 1
        if matched_here:
            hits.append({"term": term, "category": category})
    return hits, new_spans


def check_title_like(
    text: str,
    field_label: str,
    lexicon: dict[str, list[tuple[str, str]]],
    *,
    is_alias: bool = False,
) -> dict[str, Any]:
    norm = normalize_text(text)
    char_len = len(norm)
    cjk_len = count_cjk_chars(norm)
    errors: list[str] = []
    warnings: list[str] = []

    if char_len == 0:
        errors.append(f"{field_label}为空")
        return {
            "text": norm,
            "char_count": 0,
            "cjk_count": 0,
            "status": "FAIL",
            "errors": errors,
            "warnings": warnings,
        }

    if is_alias:
        if char_len < 4 or char_len > 6:
            errors.append(f"短剧别名（含标点）为 {char_len} 字，未落在 4–6 字规范区间内")
    else:
        if char_len < 2:
            errors.append(f"字数过短（{char_len}字），建议 4–12 字")
        elif char_len > 30:
            errors.append(f"字数超出平台 30 字上限（当前 {char_len} 字）")
        elif char_len > 15:
            warnings.append(f"字数偏长（{char_len}字），超过 15 字在竖屏信息流易被截断，建议 4–12 字")

    # Forbidden symbols (including 《》 in backend input)
    bad_syms = sorted(set(TITLE_FORBIDDEN_SYMBOLS_RE.findall(norm)))
    if bad_syms:
        errors.append(f"包含禁止符号（后台录入不带书名号及特殊符号）：{''.join(bad_syms)}")

    # Emotion punctuation warning
    emo_punct = sorted(set(TITLE_EMOTION_PUNCT_RE.findall(norm)))
    if emo_punct:
        warnings.append(f"包含强情绪标点（{''.join(emo_punct)}），剧名/别名建议优先无标点或仅用逗号/冒号")

    # Homogeneity pattern: 【XXX后，XX】
    if HOMOGENEOUS_AFTER_RE.search(norm):
        errors.append("命中剧名结构同质化红线：【XXX后，XX】")

    # Hard lexicon matches
    hard_spans: list[tuple[int, int]] = []

    for key, label in (
        ("hard_all", "全字段严禁词"),
        ("title_colloquial_hard", "名称/别名口语词零容忍"),
        ("title_hard_body_warn", "名称/别名严控词"),
    ):
        hits, spans = find_term_matches(norm, lexicon[key], hard_spans)
        hard_spans.extend(spans)
        for h in hits:
            errors.append(f"命中{label}「{h['term']}」（{h['category']}）")

    # Regex: X婿 variants not already covered
    for m in XU_VARIANT_RE.finditer(norm):
        span = m.span()
        if not any(s <= span[0] and span[1] <= e for s, e in hard_spans):
            hard_spans.append(span)
            errors.append(f"命中婿系风险构词「{m.group(0)}」")

    # Warn lexicon matches (skipping spans already covered by hard errors)
    warn_spans = list(hard_spans)
    for key, label in (
        ("warn_all", "风险预警词"),
        ("title_only_warn", "名称/别名风险预警"),
    ):
        hits, spans = find_term_matches(norm, lexicon[key], warn_spans)
        warn_spans.extend(spans)
        for h in hits:
            warnings.append(f"触发{label}「{h['term']}」（{h['category']}），请核对语境或替换")

    # Regex: X少 (excluding safe compounds like 少年/少女/多少/不少)
    for m in SHAO_VARIANT_RE.finditer(norm):
        word = m.group(0)
        span = m.span()
        if any(s <= span[0] and span[1] <= e for s, e in warn_spans):
            continue
        if word in SAFE_SHAO_WORDS:
            continue
        next_char = norm[span[1] : span[1] + 1]
        if next_char in SAFE_SHAO_FOLLOW:
            continue
        warnings.append(f"疑似霸总称谓构词「{word}」，请核对是否为「XX少」套路")

    # Regex: 宠X variants
    for m in CHONG_VARIANT_RE.finditer(norm):
        span = m.span()
        if not any(s <= span[0] and span[1] <= e for s, e in warn_spans):
            warnings.append(f"疑似霸总宠溺构词「{m.group(0)}」，请核对是否存在擦边/套路风险")

    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "text": norm,
        "char_count": char_len,
        "cjk_count": cjk_len,
        "status": status,
        "errors": errors,
        "warnings": warnings,
    }


def check_synopsis(
    text: str,
    protagonists: list[str],
    lexicon: dict[str, list[tuple[str, str]]],
) -> dict[str, Any]:
    norm = normalize_text(text)
    char_len = len(norm)
    cjk_len = count_cjk_chars(norm)
    errors: list[str] = []
    warnings: list[str] = []

    if char_len < 100 or char_len > 200:
        errors.append(f"简介字数（含标点）为 {char_len} 字，未落在硬性区间 100–200 字内")
    elif char_len < 115 or char_len > 185:
        warnings.append(f"简介字数（含标点）为 {char_len} 字，接近边界，建议调整至 130–175 字更稳妥")

    if protagonists:
        missing = [name for name in protagonists if name and name not in norm]
        if missing:
            errors.append(f"简介缺少必填主角姓名：{'、'.join(missing)}")
    else:
        warnings.append("未传入主角姓名参数（--protagonist），未能自动核验主角全名是否包含")

    bad_syms = sorted(set(BODY_FORBIDDEN_SYMBOLS_RE.findall(norm)))
    if bad_syms:
        errors.append(f"包含禁止特殊符号：{''.join(bad_syms)}")

    hard_spans: list[tuple[int, int]] = []
    hits, spans = find_term_matches(norm, lexicon["hard_all"], hard_spans)
    hard_spans.extend(spans)
    for h in hits:
        errors.append(f"命中全字段严禁词「{h['term']}」（{h['category']}）")

    # Note: title_colloquial_hard (了/嘛/哒/呢/啦) is intentionally allowed in synopsis
    warn_spans = list(hard_spans)
    for key, label in (
        ("title_hard_body_warn", "高危剧情词预警（建议中性转译）"),
        ("warn_all", "风险预警词"),
    ):
        hits, spans = find_term_matches(norm, lexicon[key], warn_spans)
        warn_spans.extend(spans)
        for h in hits:
            warnings.append(f"触发{label}「{h['term']}」（{h['category']}）")

    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "text": norm,
        "char_count": char_len,
        "cjk_count": cjk_len,
        "protagonists_checked": protagonists,
        "status": status,
        "errors": errors,
        "warnings": warnings,
    }


def check_tagline(
    text: str,
    lexicon: dict[str, list[tuple[str, str]]],
) -> dict[str, Any]:
    norm = normalize_text(text)
    char_len = len(norm)
    cjk_len = count_cjk_chars(norm)
    errors: list[str] = []
    warnings: list[str] = []

    if char_len == 0:
        errors.append("一句话推荐为空")
    elif char_len > 12:
        errors.append(f"一句话推荐字数（含标点）为 {char_len} 字，超出 12 字硬上限")

    bad_syms = sorted(set(TITLE_FORBIDDEN_SYMBOLS_RE.findall(norm)))
    if bad_syms:
        errors.append(f"包含禁止符号：{''.join(bad_syms)}")

    hard_spans: list[tuple[int, int]] = []
    hits, spans = find_term_matches(norm, lexicon["hard_all"], hard_spans)
    hard_spans.extend(spans)
    for h in hits:
        errors.append(f"命中全字段严禁词「{h['term']}」（{h['category']}）")

    # Note: title_colloquial_hard (了/嘛/哒/呢/啦) is intentionally allowed in taglines
    warn_spans = list(hard_spans)
    for key, label in (
        ("title_hard_body_warn", "高危词预警（建议中性转译）"),
        ("warn_all", "风险预警词"),
    ):
        hits, spans = find_term_matches(norm, lexicon[key], warn_spans)
        warn_spans.extend(spans)
        for h in hits:
            warnings.append(f"触发{label}「{h['term']}」（{h['category']}）")

    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "text": norm,
        "char_count": char_len,
        "cjk_count": cjk_len,
        "status": status,
        "errors": errors,
        "warnings": warnings,
    }


def _to_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [val] if val.strip() else []
    if isinstance(val, list):
        return [str(v) for v in val if str(v).strip()]
    return [str(val)]


def load_payload(args: argparse.Namespace) -> dict[str, list[str]]:
    payload: dict[str, list[str]] = {
        "titles": [],
        "aliases": [],
        "protagonists": [],
        "synopses": [],
        "taglines": [],
    }
    if args.input:
        if args.input == "-":
            raw = sys.stdin.read()
        else:
            raw = Path(args.input).read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON input must be an object")
        payload["titles"].extend(_to_list(data.get("title")))
        payload["titles"].extend(_to_list(data.get("titles")))
        payload["aliases"].extend(_to_list(data.get("alias")))
        payload["aliases"].extend(_to_list(data.get("aliases")))
        payload["protagonists"].extend(_to_list(data.get("protagonist")))
        payload["protagonists"].extend(_to_list(data.get("protagonists")))
        payload["synopses"].extend(_to_list(data.get("synopsis")))
        payload["synopses"].extend(_to_list(data.get("synopses")))
        payload["taglines"].extend(_to_list(data.get("tagline")))
        payload["taglines"].extend(_to_list(data.get("taglines")))

    payload["titles"].extend(args.title or [])
    payload["aliases"].extend(args.alias or [])
    payload["protagonists"].extend(args.protagonist or [])
    payload["synopses"].extend(args.synopsis or [])
    payload["taglines"].extend(args.tagline or [])
    return payload


def format_report(results: dict[str, Any]) -> str:
    lines: list[str] = []
    summary = results["summary"]
    lines.append(
        f"上剧信息机检汇总：{summary['overall']} "
        f"(通过 {summary['pass']} / 预警 {summary['warn']} / 拦截 {summary['fail']})"
    )
    lines.append(f"词库来源：{results['lexicon_path']}")
    lines.append("")

    sections = [
        ("titles", "1. 短剧名称"),
        ("aliases", "2. 短剧别名（4–6字）"),
        ("synopses", "3. 短剧简介（100–200字含标点，含主角姓名）"),
        ("taglines", "4. 一句话推荐（≤12字含标点）"),
    ]
    for key, heading in sections:
        items = results[key]
        if not items:
            continue
        lines.append(f"## {heading}")
        for idx, item in enumerate(items, 1):
            badge = {"PASS": "[PASS]", "WARN": "[WARN]", "FAIL": "[FAIL]"}[item["status"]]
            preview = item["text"]
            if len(preview) > 48 and key == "synopses":
                preview = preview[:48] + "..."
            lines.append(
                f"{idx}. {badge} {preview} "
                f"（含标点 {item['char_count']} 字 / 汉字 {item['cjk_count']} 字）"
            )
            for err in item["errors"]:
                lines.append(f"   - [FAIL] {err}")
            for warn in item["warnings"]:
                lines.append(f"   - [WARN] {warn}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="校验微短剧/漫剧上剧四件套（剧名、别名、100-200字简介、12字内一句话推荐）合规与字数。"
    )
    parser.add_argument("--input", help="JSON 文件路径，或传入 '-' 从标准输入读取")
    parser.add_argument("--lexicon", default=str(DEFAULT_LEXICON_PATH), help="合规词库 Markdown 路径")
    parser.add_argument("--title", action="append", help="待检短剧名称（可重复传多个）")
    parser.add_argument("--alias", action="append", help="待检短剧别名（可重复传多个）")
    parser.add_argument("--protagonist", action="append", help="主角全名（可重复传多个，用于校验简介）")
    parser.add_argument("--synopsis", action="append", help="待检短剧简介（可重复传多个）")
    parser.add_argument("--tagline", action="append", help="待检一句话推荐（可重复传多个）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    args = parser.parse_args()

    lexicon_path = Path(args.lexicon)
    lexicon = load_lexicon(lexicon_path)
    payload = load_payload(args)

    if not any(payload[k] for k in ("titles", "aliases", "synopses", "taglines")):
        parser.error("请至少提供一个待校验项（--title / --alias / --synopsis / --tagline 或 --input）")

    results: dict[str, Any] = {
        "lexicon_path": str(lexicon_path),
        "titles": [check_title_like(t, "短剧名称", lexicon) for t in payload["titles"]],
        "aliases": [check_title_like(a, "短剧别名", lexicon, is_alias=True) for a in payload["aliases"]],
        "synopses": [check_synopsis(s, payload["protagonists"], lexicon) for s in payload["synopses"]],
        "taglines": [check_tagline(g, lexicon) for g in payload["taglines"]],
    }

    all_items = results["titles"] + results["aliases"] + results["synopses"] + results["taglines"]
    counts = {
        "pass": sum(1 for x in all_items if x["status"] == "PASS"),
        "warn": sum(1 for x in all_items if x["status"] == "WARN"),
        "fail": sum(1 for x in all_items if x["status"] == "FAIL"),
    }
    counts["overall"] = "FAIL" if counts["fail"] > 0 else ("WARN" if counts["warn"] > 0 else "PASS")
    results["summary"] = counts

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(format_report(results), end="")

    return 1 if counts["fail"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
