#!/usr/bin/env python3
"""Build the AegisOps PDFs in docs/ from the Markdown sources in docs/pdf-src/.

Needs: pip install weasyprint markdown   (WeasyPrint also needs Pango, present on Ubuntu)
Usage: python3 docs/pdf-src/build_pdfs.py
"""
import html as htmllib
import re
from pathlib import Path

import markdown
from weasyprint import HTML

SRC = Path(__file__).resolve().parent
OUT = SRC.parent
DOCS = {
    "phase6_cicd_guide.md": "AegisOps_Phase6_CICD_Guide.pdf",
    "project_report.md": "AegisOps_Project_Report.pdf",
    "how_it_works.md": "AegisOps_How_It_Works.pdf",
    "viva_demo_guide.md": "AegisOps_Viva_Demo_Guide.pdf",
}

css = (SRC / "style.css").read_text()

# Code blocks: diagrams and wide blocks keep their line layout (no wrapping) and
# shrink to fit the page width; blocks of up to 45 lines are kept on one page.
PAGE_PT, CHAR_EM, BASE_PT, MIN_PT = 462.0, 0.602, 7.9, 5.6


LIST_ITEM = re.compile(r"^(\s*)([*-]|\d+\.) ")


def normalize_lists(text):
    """Python-Markdown needs a blank line before a list and 4-space nesting."""
    out, in_code, prev = [], False, ""
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else LIST_ITEM.match(line)
        if m:
            indent = len(m.group(1))
            if 0 < indent < 4:
                line = "    " + line.lstrip()
            if prev.strip() and not LIST_ITEM.match(prev) and not prev.startswith(" "):
                out.append("")
        out.append(line)
        prev = line
    return "\n".join(out)


def fit_pre(match):
    inner = match.group(1)
    lines = htmllib.unescape(re.sub(r"<[^>]+>", "", inner)).split("\n")
    longest = max(len(line) for line in lines)
    styles = []
    size = min(BASE_PT, PAGE_PT / (CHAR_EM * max(longest, 1)))
    if size >= MIN_PT:
        styles += ["white-space: pre", f"font-size: {size:.2f}pt"]
    if len(lines) <= 45:
        styles.append("page-break-inside: avoid")
    style = f' style="{"; ".join(styles)}"' if styles else ""
    return f"<pre{style}>{inner}</pre>"

for src, pdf in DOCS.items():
    if not (SRC / src).exists():
        continue
    text = (SRC / src).read_text()
    title = text.splitlines()[0].lstrip("<!- ").rstrip(" ->")  # first line: <!-- title -->
    text = normalize_lists(text)
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "md_in_html", "toc", "sane_lists"],
                         extension_configs={"toc": {"toc_depth": "1-2"}})
    body = re.sub(r"<pre>(.*?)</pre>", fit_pre, body, flags=re.S)
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title>
<style>{css}</style></head><body data-title="{title}">{body}</body></html>"""
    HTML(string=html, base_url=str(SRC)).write_pdf(OUT / pdf)
    print("wrote", OUT / pdf)
