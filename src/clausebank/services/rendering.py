"""Sandboxed template rendering, static analysis, legal-drafting filters and DOCX output.

Templates use Jinja2 syntax inside a SandboxedEnvironment with StrictUndefined:
authors cannot reach Python internals, and a typo in a variable name fails
loudly instead of silently printing nothing into a contract.
"""

from __future__ import annotations

import io
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError, meta, nodes
from jinja2.exceptions import SecurityError
from jinja2.sandbox import SandboxedEnvironment

from .errors import InvalidInput

BUILTINS = {"clause", "today", "loop", "range", "true", "false", "none"}

_ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = ["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def number_words(n: int) -> str:
    """Australian/British style number words.

    >>> number_words(120450)
    'one hundred and twenty thousand, four hundred and fifty'
    >>> number_words(1_000_001)
    'one million and one'
    """
    if n < 0:
        return "minus " + number_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        rest = n % 100
        return _ONES[n // 100] + " hundred" + (" and " + number_words(rest) if rest else "")
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            head, rest = divmod(n, size)
            tail = ""
            if rest:
                tail = (" and " if rest < 100 else ", ") + number_words(rest)
            return f"{number_words(head)} {name}{tail}"
    raise AssertionError


def aud(value: Any) -> str:
    """
    >>> aud(Decimal("120450.5"))
    '$120,450.50'
    """
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"${d:,.2f}"


def amount_words(value: Any) -> str:
    """
    >>> amount_words(Decimal("1250.05"))
    'one thousand, two hundred and fifty dollars and five cents'
    """
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    dollars, cents = int(d), int((d - int(d)) * 100)
    text = f"{number_words(dollars)} dollar{'s' if dollars != 1 else ''}"
    return text + (f" and {number_words(cents)} cent{'s' if cents != 1 else ''}" if cents else "")


def long_date(value: date) -> str:
    """
    >>> long_date(date(2026, 12, 6))
    '6 December 2026'
    """
    return f"{value.day} {value:%B %Y}"


def ordinal(n: int) -> str:
    """
    >>> [ordinal(i) for i in (1, 2, 3, 11, 22)]
    ['1st', '2nd', '3rd', '11th', '22nd']
    """
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def join_and(items: list) -> str:
    """
    >>> join_and(["A", "B", "C"])
    'A, B and C'
    """
    items = [str(i) for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def make_env() -> SandboxedEnvironment:
    env = SandboxedEnvironment(
        undefined=StrictUndefined, autoescape=False, trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True
    )
    env.filters.update(
        aud=aud,
        amount_words=amount_words,
        long_date=long_date,
        ordinal=ordinal,
        number_words=number_words,
        join_and=join_and,
    )
    return env


ENV = make_env()


def analyse(body: str) -> tuple[set[str], list[str]]:
    """Return (variables used, clause keys referenced) by parsing the template AST."""
    try:
        ast = ENV.parse(body)
    except TemplateSyntaxError as exc:
        raise InvalidInput(f"template syntax error on line {exc.lineno}: {exc.message}") from exc
    variables = meta.find_undeclared_variables(ast) - BUILTINS
    clauses: list[str] = []
    for call in ast.find_all(nodes.Call):
        if isinstance(call.node, nodes.Name) and call.node.name == "clause":
            if not call.args or not isinstance(call.args[0], nodes.Const):
                raise InvalidInput("clause() must be called with a literal clause key, e.g. clause('governing-law')")
            if call.args[0].value not in clauses:
                clauses.append(call.args[0].value)
    return variables, clauses


def render(body: str, values: dict[str, Any], clause_bodies: dict[str, str], today: date | None = None) -> str:
    """Render a template; clause() inlines clause bodies, which may use the same variables."""
    context = {**values, "today": today or date.today()}

    def clause(key: str) -> str:
        if key not in clause_bodies:
            raise InvalidInput(f"clause {key!r} is not available")
        return ENV.from_string(clause_bodies[key]).render(context).strip()

    try:
        text = ENV.from_string(body).render({**context, "clause": clause})
    except UndefinedError as exc:
        raise InvalidInput(f"template referenced an undefined value: {exc.message}") from exc
    except SecurityError as exc:
        raise InvalidInput(f"template attempted a blocked operation: {exc}") from exc
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


# ── DOCX ────────────────────────────────────────────────────────────────────
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def to_docx(markdown: str, *, title: str, footer: str) -> bytes:
    """Convert the small Markdown subset templates use (#, ##, numbered and bulleted lines, **bold**) to Word."""
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.core_properties.title = title
    style = doc.styles["Normal"]
    style.font.name, style.font.size = "Calibri", Pt(11)
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if line.startswith("# "):
            doc.add_heading(line[2:], level=1)
            continue
        if line.startswith("## "):
            doc.add_heading(line[3:], level=2)
            continue
        if re.match(r"^\d+(\.\d+)*\.? ", line):
            para = doc.add_paragraph()
        elif line.startswith(("- ", "* ")):
            para = doc.add_paragraph(style="List Bullet")
            line = line[2:]
        else:
            para = doc.add_paragraph()
        pos = 0
        for m in _BOLD.finditer(line):
            para.add_run(line[pos : m.start()])
            para.add_run(m.group(1)).bold = True
            pos = m.end()
        para.add_run(line[pos:])
    section = doc.sections[0]
    section.footer.paragraphs[0].text = footer
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
