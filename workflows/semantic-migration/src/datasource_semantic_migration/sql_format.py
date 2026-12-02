"""SQL laid out to read: line breaks and indentation only, for the reports.

The SQL a report shows is the SQL that ran, so formatting never changes a token: no keyword is rewritten, no quote
or name changes, nothing is added or removed. Only whitespace between tokens changes. A clause that fits on one
line stays on one line; longer ones break at CASE branches (WHEN, ELSE, END), AND / OR, query clauses (FROM,
WHERE, JOIN, ...), and list commas, and long brackets open onto their own indented lines.
"""

from __future__ import annotations

import re
from html import escape

WIDTH = 100
INDENT = 2

TOKEN = re.compile(
    r"--[^\n]*"  # a line comment, kept as it is (a line break always follows)
    r"|/\*.*?\*/"
    r"|'(?:[^'\\]|\\.|'')*'"
    r'|"(?:[^"\\]|\\.)*"'
    r"|`(?:[^`]|``)*`"
    r"|\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
    r"|[A-Za-z_][\w$]*"
    r"|<=>|<=|>=|<>|!=|\|\||::|->|=>"
    r"|\S",
    re.DOTALL,
)
# Words after which a bracket is not a function call: AND (, IN (, OVER (, ...
SPACED_BEFORE_BRACKET = {
    "and", "or", "not", "in", "as", "on", "over", "then", "else", "when", "case", "from", "join", "where", "select",
    "by", "exists", "any", "all", "union", "is", "between", "having", "with", "using", "filter", "values", "=>",
}
CLAUSES = {"select", "from", "where", "group", "order", "having", "limit", "union", "window", "qualify"}
JOINS = {"join", "left", "right", "inner", "full", "cross", "anti", "semi"}


def tokens(sql: str) -> list[str]:
    return TOKEN.findall(sql or "")


def _groups(items: list[str]) -> list:
    """Tokens nested by brackets: a bracket group is a list starting with '(' and ending with ')'."""
    stack: list[list] = [[]]
    for token in items:
        if token == "(":
            stack.append(["("])
        elif token == ")" and len(stack) > 1:
            group = stack.pop()
            group.append(")")
            stack[-1].append(group)
        else:
            stack[-1].append(token)
    while len(stack) > 1:  # Unbalanced: keep what is there.
        group = stack.pop()
        stack[-1].extend(group)
    return stack[0]


def _last_token(node) -> str:
    while isinstance(node, list):
        node = node[-1] if node else ""
    return node


def _first_token(node) -> str:
    while isinstance(node, list):
        node = node[0] if node else ""
    return node


def _joined(previous: str, current: str) -> bool:
    """Whether two neighbouring tokens are written without a space."""
    if current in {")", ",", ".", "::"} or previous in {"(", ".", "::"}:
        return True
    if current == "(":
        return bool(re.match(r"[A-Za-z_`]", previous)) and previous.casefold() not in SPACED_BEFORE_BRACKET
    return False


def _flat(nodes: list) -> str:
    text, previous = "", ""
    for node in nodes:
        piece = _flat(node) if isinstance(node, list) else node
        first = _first_token(node)
        if text and not _joined(previous, first) and not previous.startswith("--"):
            text += " "
        elif previous.startswith("--"):
            text += "\n"
        text += piece
        previous = _last_token(node)
    return text


def _has_comment(nodes: list) -> bool:
    return any(_has_comment(node) if isinstance(node, list) else node.startswith("--") for node in nodes)


def _lines(nodes: list, indent: int) -> list[str]:
    """The nodes laid out from this indent: one line when they fit, else broken at clauses and long brackets."""
    flat = _flat(nodes)
    if indent + len(flat) <= WIDTH and "\n" not in flat:
        return [" " * indent + flat]
    out: list[str] = []
    line: list = []
    level = indent
    cases: list[int] = []  # Indent of each open CASE.
    condition: int | None = None  # Where AND / OR continue the current condition.
    condition_broken = False  # The current WHEN's condition spans lines: its THEN starts a line too.
    clause_body = False  # Inside a query clause (SELECT list, WHERE conditions): one indent deeper.

    def flush(next_level: int) -> None:
        nonlocal line, level
        if line:
            out.extend(_line(line, level))
        line, level = [], next_level

    for position, node in enumerate(nodes):
        word = node.casefold() if isinstance(node, str) else ""
        previous = nodes[position - 1].casefold() if position and isinstance(nodes[position - 1], str) else ""
        body = indent + INDENT if clause_body else indent
        if word in {"when", "else"} and cases:
            flush(cases[-1] + INDENT)
            condition, condition_broken = level + INDENT, False
        elif word == "end" and cases:
            flush(cases.pop())
            condition, condition_broken = None, False
        elif word == "then" and condition_broken and line:
            flush(condition if condition is not None else level)
            condition_broken = False
        elif word in {"and", "or"} and previous != "between" and line:
            flush(condition if condition is not None else level)
            condition_broken = True
        elif (word in CLAUSES or (word in JOINS and previous not in JOINS)) and line:
            flush(indent)
            condition, clause_body = None, False
        elif word == "on" and line:
            flush(indent + INDENT)
            condition = level + INDENT
        line.append(node)
        if word == "case":
            cases.append(level)
        # A query clause keyword stands alone; what it holds goes one indent deeper (GROUP BY and ORDER BY after BY).
        if (word in CLAUSES - {"group", "order", "union", "limit"}) or (word == "by" and previous in {"group", "order"}):
            flush(indent + INDENT)
            clause_body = True
            condition = indent + INDENT
        elif node == "," and not cases:
            flush(body if clause_body else level)
        elif isinstance(node, str) and node.startswith("--"):
            flush(level)
    flush(level)
    return out


def _line(nodes: list, level: int) -> list[str]:
    """One logical line; a bracket group too long to stay on it opens onto its own indented lines, and a line too
    long to fit continues one indent deeper."""
    flat = _flat(nodes)
    if level + len(flat) <= WIDTH and not _has_comment(nodes):
        return [" " * level + flat]
    out: list[str] = []
    text, previous = "", ""
    at = level  # Indent of the line being written.
    for node in nodes:
        first = _first_token(node)
        gap = "" if not text or _joined(previous, first) else " "
        if isinstance(node, list) and len(node) > 2:
            inner = _flat(node)
            if at + len(text) + len(gap) + len(inner) > WIDTH or _has_comment(node):
                out.append(" " * at + text + gap + "(")
                out.extend(_lines(node[1:-1], at + INDENT))
                text, previous = ")", ")"
                continue
        piece = _flat(node) if isinstance(node, list) else node
        if text and at + len(text) + len(gap) + len(piece) > WIDTH and not isinstance(node, list):
            out.append(" " * at + text)
            text, at = piece, level + INDENT
        else:
            text += gap + piece
        previous = _last_token(node)
        if isinstance(node, str) and node.startswith("--"):
            out.append(" " * at + text)
            text, previous = "", ""
    if text:
        out.append(" " * at + text)
    return out


def format_sql(sql: str | None) -> str:
    """The SQL with line breaks and indentation for reading; every token unchanged and in order."""
    if not sql or not str(sql).strip():
        return str(sql or "")
    found = tokens(str(sql))
    return "\n".join(line.rstrip() for line in _lines(_groups(found), 0))


# SQL longer than this is folded in the HTML reports, with its line count.
FOLD_LINES = 12


def sql_html(sql: str | None, label: str | None = None) -> str:
    """HTML: SQL as a code block that keeps its line breaks; long SQL folded under its label and line count."""
    text = str(sql or "").strip("\n")
    if not text.strip():
        return ""
    block = f"<pre class='sql'><code>{escape(text)}</code></pre>"
    count = text.count("\n") + 1
    if count > FOLD_LINES:
        return f"<details class='sql'><summary>{escape(label or 'SQL')} · {count} lines</summary>{block}</details>"
    return (f"<p class='edit-label'>{escape(label)}</p>" if label else "") + block
