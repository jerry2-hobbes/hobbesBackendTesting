import re
from typing import List


def strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        first_end = t.find("\n")
        if first_end != -1:
            t = t[first_end + 1:]
        if t.endswith("```"):
            t = t[:-3]
        return t.strip()
    return t


def extract_json_segment(text: str) -> str:
    t = strip_code_fence(text)
    lb = t.find("[")
    rb = t.rfind("]")
    if 0 <= lb < rb:
        return t[lb: rb + 1]
    lb = t.find("{")
    rb = t.rfind("}")
    if 0 <= lb < rb:
        return t[lb: rb + 1]
    return t


def strip_preamble_and_trailing(text: str) -> str:
    if not text:
        return text
    lines = text.splitlines()
    out: List[str] = []
    in_code = False
    report_started = False
    heading_re = re.compile(r"^(##+\s+|[-•]\s+|[\u2192\u2022\u25CF\u25AA\u25AB]|[\U0001F300-\U0001FAFF])|^(Session|Report|Overview|Summary|Findings|Recommendations|Insights|Analysis)\b", re.IGNORECASE)
    preamble_re = re.compile(r"^(i\'ll|i will|let me|now let me|i can see|checking|connecting|querying|first,|next,|great!|perfect!|now)\b", re.IGNORECASE)
    for ln in lines:
        s = ln.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if s.startswith("Cost:"):
            break
        if s.startswith("{") and not report_started:
            continue
        if not report_started:
            if heading_re.search(s):
                report_started = True
                if s:
                    out.append(ln)
                continue
            if preamble_re.search(s) or not s:
                continue
            report_started = True
            out.append(ln)
        else:
            out.append(ln)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def bullets_on_own_lines(text: str) -> str:
    if not text:
        return text
    out_lines: List[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if "•" in s:
            parts = [p.strip() for p in s.split("•") if p.strip()]
            if len(parts) >= 2 or s.startswith("•"):
                for p in parts:
                    out_lines.append(f"• {p}")
                continue
        if s.count(" - ") >= 2 and not s.startswith("-"):
            parts = [p.strip(" -") for p in re.split(r"\s-\s", s) if p.strip(" -")]
            if len(parts) >= 2:
                for p in parts:
                    out_lines.append(f"- {p}")
                continue
        out_lines.append(ln)
    return "\n".join(out_lines)


def preview(text: str, limit: int = 200) -> str:
    """Return a single-line safe preview of text, truncated to limit."""
    if text is None:
        return ""
    s = str(text).replace("\n", " ")
    return s[:limit] + ("…" if len(s) > limit else "")
