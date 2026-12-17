"""Batch download wildcard expansion and EF2/TXT import-export utilities."""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import Iterable

from .models import DownloadItem
from .utils import is_valid_http_url

_BRACKET_NUM_RE = re.compile(r"\[(\d+)-(\d+)(?::(\d+))?\]")
_BRACKET_ALPHA_RE = re.compile(r"\[([a-zA-Z])-([a-zA-Z])(?::(\d+))?\]")
_MAX_BATCH_URLS = 10000


def expand_batch_pattern(
    pattern: str,
    *,
    wildcard_type: str = "numbers",
    start: str = "1",
    end: str = "10",
    step: int = 1,
    wildcard_size: int = 2,
) -> list[str]:
    """Expand IDM batch wildcard URLs supporting `[01-20]`, `[a-z]`, and `*` syntax."""
    raw = pattern.strip()
    if not raw:
        return []

    step = max(1, int(step))
    wildcard_size = max(1, int(wildcard_size))

    # 1. Check inline bracket ranges first: e.g. https://site.com/img_[01-20].jpg or [a-e]
    tokens: list[tuple[int, int, list[str]]] = []
    for m in _BRACKET_NUM_RE.finditer(raw):
        s_str, e_str, step_str = m.group(1), m.group(2), m.group(3)
        pad = len(s_str) if s_str.startswith("0") and len(s_str) > 1 else 0
        s_num, e_num = int(s_str), int(e_str)
        st = max(1, int(step_str)) if step_str else step
        if s_num <= e_num:
            vals = [f"{n:0{pad}d}" if pad else str(n) for n in range(s_num, e_num + 1, st)]
        else:
            vals = [f"{n:0{pad}d}" if pad else str(n) for n in range(s_num, e_num - 1, -st)]
        tokens.append((m.start(), m.end(), vals[:_MAX_BATCH_URLS]))

    for m in _BRACKET_ALPHA_RE.finditer(raw):
        s_ch, e_ch, step_str = m.group(1), m.group(2), m.group(3)
        st = max(1, int(step_str)) if step_str else step
        s_ord, e_ord = ord(s_ch), ord(e_ch)
        if s_ord <= e_ord:
            vals = [chr(c) for c in range(s_ord, e_ord + 1, st)]
        else:
            vals = [chr(c) for c in range(s_ord, e_ord - 1, -st)]
        tokens.append((m.start(), m.end(), vals[:_MAX_BATCH_URLS]))

    if tokens:
        tokens.sort(key=lambda t: t[0])
        parts: list[str] = []
        value_lists: list[list[str]] = []
        cursor = 0
        for t_start, t_end, vals in tokens:
            if t_start < cursor:
                continue
            parts.append(raw[cursor:t_start])
            parts.append("{}")
            value_lists.append(vals)
            cursor = t_end
        parts.append(raw[cursor:])
        template = "".join(parts)

        results: list[str] = []
        for combo in itertools.product(*value_lists):
            candidate = template.format(*combo)
            results.append(candidate)
            if len(results) >= _MAX_BATCH_URLS:
                break
        return results

    # 2. Classic IDM '*' wildcard syntax
    if "*" in raw:
        vals: list[str] = []
        if wildcard_type == "letters":
            s_ch = (start or "a")[0]
            e_ch = (end or "z")[0]
            s_ord, e_ord = ord(s_ch), ord(e_ch)
            if s_ord <= e_ord:
                vals = [chr(c) for c in range(s_ord, e_ord + 1, step)]
            else:
                vals = [chr(c) for c in range(s_ord, e_ord - 1, -step)]
        else:
            try:
                s_num = int(start)
                e_num = int(end)
            except ValueError:
                return []
            if s_num <= e_num:
                rng = range(s_num, e_num + 1, step)
            else:
                rng = range(s_num, e_num - 1, -step)
            for n in rng:
                vals.append(f"{n:0{wildcard_size}d}")
                if len(vals) >= _MAX_BATCH_URLS:
                    break
        return [raw.replace("*", v) for v in vals]

    return [raw]


def export_ef2(items: Iterable[DownloadItem], filepath: str | Path) -> int:
    """Export DownloadItems in classic IDM .ef2 text block format."""
    blocks: list[str] = []
    count = 0
    for item in items:
        lines = ["<", item.url]
        if item.referer:
            lines.append(f"referer: {item.referer}")
        if item.cookies:
            lines.append(f"cookie: {item.cookies}")
        if item.user_agent:
            lines.append(f"User-Agent: {item.user_agent}")
        if item.description:
            lines.append(f"description: {item.description}")
        lines.append(">")
        blocks.append("\n".join(lines))
        count += 1

    Path(filepath).write_text("\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")
    return count


def import_ef2(filepath: str | Path) -> list[dict[str, str]]:
    """Parse an IDM .ef2 export file into a list of download entry dicts."""
    text = Path(filepath).read_text(encoding="utf-8", errors="replace")
    entries: list[dict[str, str]] = []
    in_block = False
    current: dict[str, str] = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == "<":
            in_block = True
            current = {"url": "", "referer": "", "cookies": "", "user_agent": "", "description": ""}
            continue
        if line == ">":
            if in_block and is_valid_http_url(current.get("url", "")):
                entries.append(current)
            in_block = False
            current = {}
            continue
        if not in_block or not line:
            continue

        if not current["url"] and is_valid_http_url(line):
            current["url"] = line
        elif ":" in line:
            key, val = line.split(":", 1)
            k = key.strip().lower()
            v = val.strip()
            if k == "referer":
                current["referer"] = v
            elif k == "cookie":
                current["cookies"] = v
            elif k == "user-agent":
                current["user_agent"] = v
            elif k == "description":
                current["description"] = v
    return entries


def export_txt(items: Iterable[DownloadItem], filepath: str | Path) -> int:
    """Export download URLs to a plain-text file (one URL per line)."""
    urls = [item.url for item in items if item.url]
    Path(filepath).write_text("\n".join(urls) + ("\n" if urls else ""), encoding="utf-8")
    return len(urls)


def import_txt(filepath: str | Path) -> list[str]:
    """Import HTTP(S) URLs from a plain-text file."""
    text = Path(filepath).read_text(encoding="utf-8", errors="replace")
    urls: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        candidate = line.strip()
        if is_valid_http_url(candidate) and candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)
    return urls
