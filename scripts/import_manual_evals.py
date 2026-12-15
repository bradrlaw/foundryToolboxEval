"""Import a manual-eval spreadsheet and its transcripts as recorded transcripts (schemas/transcript.schema.json).

Testers who grade an agent by hand often keep a sheet with a row per prompt (what a good answer looks like, the skills
the agent should use, and their grade) and save each conversation as a text file. This turns them into a JSONL file
that scripts/validate_eval_jsonl.py validates and evals/run_cloud_eval.py --transcripts judges, setting the judge's
verdicts against the human grades.

The sheet (.xlsx or .csv) needs a header row. Columns are found by their header, ignoring case, spaces and
punctuation; --column FIELD=HEADER names others:
  id               Prompt#, Prompt ID, ID, #, Case ID (required)
  prompt           Prompt, Question (required)
  rubric           Expected Pattern, Rubric, Expected Answer
  expected_skills  Expected Skills to be used, Expected Skills, Expected Tools
  actual_skills    Actual Skills Used, Actual Skills
  status           Evaluation Status, Status, Grade
  score            Overall Score, Score
  color            Color, Colour, RAG
  comments         Comments, Comment
  category         Category

How cells are read:
- rubric: sections headed "A GOOD ANSWER", "EVIDENCE", "OK", "MUST" and "RED FLAGS", each heading on its own line
  with the section's text after a colon or on the lines below; text before the first heading is the good answer. A
  bullet starts an item and other lines continue it.
- expected_skills: "·", "→", ",", ";" or "and" separate skills that are all needed; "a or b", "a / b" and "a (or b)"
  are alternatives; "(+ a, b)" lists optional skills; other parentheses are dropped.
- actual_skills: the skills used, with supporting ones in "(+ a, b)", then "Routing: Yes", "Partial" or "No",
  optionally with a note after a dash or in parentheses.
- status: the first line is the grade: Correct, Partially correct or Incorrect (also pass, partial, fail and the
  like); bullets below it are the grader's findings. An empty status leaves the transcript ungraded.
- score: a whole number from 1 to 5.

Each row's conversation is the file --name (default response{id}.txt) in --transcripts (default: the sheet's
folder). It starts with the agent's reply to the prompt, which is in the sheet. A line "You said" (--user-marker)
starts a message from the tester, which runs to the next blank line; the agent's reply follows. A "Skills used"
footer (--footer) ends a reply, with the skills after a colon, else on the lines below. The footer is taken out of
the reply and its skills kept apart; text after the last footer, such as the names of sources, is dropped. Files
named <transcript name>-*, such as response3-chart.png, are listed as attachments.

Each transcript's import_notes say what the importer dropped or couldn't read. Rows with problems, such as a missing
transcript or an unknown grade, are skipped and reported.

Transcripts of real evals are client data: keep the output (--out, default <sheet>.jsonl next to the sheet) out of
git. The importer warns when git doesn't ignore it.

Usage:
  python scripts/import_manual_evals.py data/manual-evals/example/manual-evals.csv --out data/transcripts/example.jsonl
  python scripts/import_manual_evals.py C:/evals/prompts.xlsx --sheet Sheet1 --id-prefix P

Exit codes: 0 every row imported, 1 some rows skipped, 2 setup error (no such file, sheet or column).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

from evals.cases import case_problems

FIELDS = {
    "id": ("Prompt#", "Prompt ID", "ID", "#", "Case ID"),
    "prompt": ("Prompt", "Question"),
    "rubric": ("Expected Pattern", "Rubric", "Expected Answer"),
    "expected_skills": ("Expected Skills to be used", "Expected Skills", "Expected Tools"),
    "actual_skills": ("Actual Skills Used", "Actual Skills"),
    "status": ("Evaluation Status", "Status", "Grade"),
    "score": ("Overall Score", "Score"),
    "color": ("Color", "Colour", "RAG"),
    "comments": ("Comments", "Comment"),
    "category": ("Category",),
}
REQUIRED = ("id", "prompt")
# The words a grade starts with, and the verdict they give; the longest that fits wins.
VERDICTS = dict(sorted({
    "correct": "pass", "pass": "pass", "passed": "pass", "partially correct": "partial", "partly correct": "partial",
    "partial": "partial", "incorrect": "fail", "not correct": "fail", "fail": "fail", "failed": "fail",
    "wrong": "fail"}.items(), key=lambda kv: -len(kv[0])))
SECTIONS = {"good answer": "good_answer", "evidence": "evidence", "ok": "acceptable", "acceptable": "acceptable",
            "must": "must", "red flags": "red_flags", "red flag": "red_flags"}
ROUTES = {"yes": "yes", "partial": "partial", "partially": "partial", "no": "no"}
NO_SKILLS = {"", "none", "n/a", "na", "-", "—"}
MAX_NOTE = 80

BULLET = re.compile(r"^(?:[•·▪◦‣*\-–]|\d+[.)])\s+")
HEADING = re.compile(r"^[\s*_#]*(?:a\s+)?(good\s+answer|evidence|ok|acceptable|must|red\s+flags?)[\s*_]*"
                     r"(?::[\s*_]*(?P<text>.*))?$", re.I)
ROUTING_LINE = re.compile(r"^routing(?![\w-])", re.I)
ROUTING = re.compile(r"^routing\s*[:\-–—]?\s*(yes|partially|partial|no)\b[\s.]*(?P<note>.*)$", re.I)
PAREN = re.compile(r"\(([^()]*)\)")
GROUPS = re.compile(r"\s*(?:[·→,;\n]|->)\s*|\s+and\s+", re.I)
ALTERNATIVES = re.compile(r"\s+(?:or|/)\s+", re.I)
# Words that start a clause after an optional skill's name, as in "(+ get_quote for listed ones; get_news optional)".
CLAUSE = re.compile(r"\s+(?:for|if|when|where|optional|to|as)\b.*$", re.I)
# Where a footer's list runs into the next answer: a ">" that isn't part of an arrow.
RUNS_ON = re.compile(r"(?<![-=])>")
# Line breaks JSON leaves unescaped that str.splitlines() splits on, so a JSONL reader would too.
LINE_BREAKS = {"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"}


class SetupError(Exception):
    """The sheet or the options can't be used."""


def _clip(text: str, limit: int = MAX_NOTE) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def cell_text(value: object) -> str:
    """A cell as text: whole numbers without a decimal point, lines without trailing spaces."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "\n".join(line.rstrip() for line in _lines(str(value).replace("_x000D_", ""))).strip()


def _key(header: str) -> str:
    return re.sub(r"[^a-z0-9#]", "", header.lower())


def find_columns(header: list[str], overrides: dict[str, str]) -> dict[str, int]:
    """{field: column index} for the fields the header has: those in `overrides` by the header given, the rest by
    the names in FIELDS. Raises SetupError if an override names no column or a required field has none."""
    keys = [_key(h) for h in header]
    named = ", ".join(repr(h) for h in header if h)
    columns: dict[str, int] = {}
    for field, wanted in overrides.items():
        if _key(wanted) not in keys:
            raise SetupError(f"--column {field}={wanted}: the sheet has no such column; it has {named}")
        columns[field] = keys.index(_key(wanted))
    for field, names in FIELDS.items():
        if field in columns:
            continue
        free = [i for i, k in enumerate(keys) if i not in columns.values()]
        found = next((i for name in names for i in free if keys[i] == _key(name)), None)
        if found is not None:
            columns[field] = found
    if missing := [f for f in REQUIRED if f not in columns]:
        looked = "; ".join(", ".join(FIELDS[f]) for f in missing)
        raise SetupError(f"the sheet has no {' or '.join(missing)} column (looked for {looked}); it has {named}. "
                         f"Name it with --column {missing[0]}=HEADER")
    return columns


def read_sheet(path: Path, sheet: str | None = None) -> list[tuple[int, list]]:
    """(row number, cells) for every row of a .csv or .xlsx file; of `sheet` or the first worksheet."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        if sheet:
            raise SetupError("--sheet goes with an .xlsx file")
        try:
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
        except (OSError, UnicodeDecodeError, csv.Error) as e:
            raise SetupError(f"cannot read {path}: {e}") from e
    elif suffix in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError:
            raise SetupError("reading .xlsx needs openpyxl: pip install -r requirements.txt") from None
        try:
            book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as e:  # openpyxl raises many kinds for a file it can't read
            raise SetupError(f"cannot read {path}: {e}") from e
        try:
            if sheet and sheet not in book.sheetnames:
                raise SetupError(f"{path.name} has no sheet {sheet!r}; it has {', '.join(book.sheetnames)}")
            rows = [list(r) for r in (book[sheet] if sheet else book.worksheets[0]).iter_rows(values_only=True)]
        finally:
            book.close()
    else:
        raise SetupError(f"{path.name}: expected an .xlsx or .csv file")
    return list(enumerate(rows, 1))


def items(lines: list[str]) -> list[str]:
    """Bulleted lines as a list: a bullet starts an item, and a line without one continues the item before it."""
    out: list[str] = []
    for line in (x.strip() for x in lines):
        if not line:
            continue
        if bullet := BULLET.match(line):
            out.append(line[bullet.end():].strip())
        elif out:
            out[-1] = f"{out[-1]} {line}".strip()
        else:
            out.append(line)
    return [x for x in out if x]


def parse_rubric(text: str) -> dict[str, list[str]]:
    """A rubric cell as {good_answer, evidence, acceptable, must, red_flags}: the sections it has."""
    sections: dict[str, list[str]] = {}
    section = "good_answer"
    for line in _lines(text):
        if heading := HEADING.match(line.strip()):
            section = SECTIONS[" ".join(heading.group(1).lower().split())]
            sections.setdefault(section, [])
            if rest := (heading.group("text") or "").strip():
                sections[section].append("• " + rest)  # the heading's text starts an item, as a bullet would
        else:
            sections.setdefault(section, []).append(line)
    return {k: found for k, v in sections.items() if (found := items(v))}


def split_skills(text: str) -> list[str]:
    """A list of skills: split on ";" if it has one, else on ","; without bullets, a leading "and" or a final "."."""
    out = []
    for part in text.split(";") if ";" in text else text.split(","):
        part = BULLET.sub("", part.strip().strip("*_").strip())
        if part := re.sub(r"^(?:and|&)\s+", "", part, flags=re.I).rstrip(".").strip():
            out.append(part)
    return out


def _optional(text: str) -> list[str]:
    """The skills in "(+ a, b for x; c optional)": the name before each clause."""
    return [name for part in re.split(r"[;,]", text) if (name := CLAUSE.sub("", part.strip()).rstrip(".").strip())]


def parse_expected_skills(text: str) -> dict | None:
    """An expected-skills cell as {text, all: [[alternatives]], optional}; None if it names no skill."""
    if " ".join(text.split()).lower() in NO_SKILLS:
        return None
    optional: list[str] = []

    def paren(m: re.Match) -> str:
        inner = m.group(1).strip()
        if inner.startswith("+"):
            optional.extend(_optional(inner[1:]))
        elif re.match(r"or\s", inner, re.I):
            return f" or {inner[2:].strip()} "
        return " "

    plain, previous = text, None
    while plain != previous:  # inner parentheses first
        plain, previous = PAREN.sub(paren, plain), plain
    groups = []
    for part in GROUPS.split(plain):
        names = (BULLET.sub("", x.strip()).rstrip(".").strip() for x in ALTERNATIVES.split(part))
        if alternatives := [name for name in names if name]:
            groups.append(alternatives)
    if not groups:
        return None
    out: dict = {"text": " ".join(text.split()), "all": groups}
    if optional:
        out["optional"] = list(dict.fromkeys(optional))
    return out


def parse_actual_skills(text: str) -> tuple[dict, list[str]]:
    """An actual-skills cell as {skills_used, supporting_skills, routing, routing_note}, with notes on what couldn't
    be read."""
    out: dict = {}
    used: list[str] = []
    supporting: list[str] = []
    notes = []

    def paren(m: re.Match) -> str:
        if (inner := m.group(1).strip()).startswith("+"):
            supporting.extend(split_skills(inner[1:]))
        return " "

    for line in (x.strip() for x in _lines(text)):
        if " ".join(line.split()).lower() in NO_SKILLS:
            continue
        if not ROUTING_LINE.match(line):
            used += split_skills(PAREN.sub(paren, line))
        elif routing := ROUTING.match(line):
            out["routing"] = ROUTES[routing.group(1).lower()]
            note = routing.group("note").strip()
            if note.startswith("(") and note.endswith(")"):
                note = note[1:-1]
            if note := note.lstrip("—–-:;, ").strip():
                out["routing_note"] = note
        else:
            notes.append(f"routing not read (expected Routing: Yes, Partial or No): {_clip(line)}")
    if used:
        out["skills_used"] = list(dict.fromkeys(used))
    if supporting:
        out["supporting_skills"] = list(dict.fromkeys(supporting))
    return out, notes


def parse_status(text: str) -> tuple[str | None, str, list[str]]:
    """A status cell as (verdict, status, findings): the verdict its first line names (None if it names none), that
    line, and the bullets below it."""
    lines = [x.strip() for x in _lines(text) if x.strip()]
    if not lines:
        return None, "", []
    status = BULLET.sub("", lines[0]).strip().rstrip(".:").strip()
    words = " ".join(re.sub(r"[^a-z]+", " ", status.lower()).split())
    verdict = next((v for k, v in VERDICTS.items() if words == k or words.startswith(k + " ")), None)
    return verdict, status, items(lines[1:])


def parse_score(value: object) -> int | None:
    """A score from 1 to 5; None if the cell is empty. Raises ValueError for anything else."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = None if isinstance(value, bool) else float(str(value).strip())
    except ValueError:
        number = None
    if number is None or not number.is_integer() or not 1 <= number <= 5:
        raise ValueError(f"score {value!r} isn't a whole number from 1 to 5")
    return int(number)


def footer_pattern(words: str) -> re.Pattern:
    """A footer line such as "Skills used: a; b" or "**Skills used**", with what follows a colon as `inline`."""
    name = r"\s+".join(map(re.escape, words.split()))
    return re.compile(rf"^[\s*_]*{name}[\s*_]*(?::[\s*_]*(?P<inline>.*?))?[\s*_]*$", re.I)


def split_answers(text: str, footer: re.Pattern, words: str = "Skills used") -> tuple[str, list[str] | None, list[str]]:
    """A reply without its footer: (text, the skills the footer lists or None without one, notes). A footer lists
    the skills after a colon, else on the next lines up to a blank line. Text after the last footer is dropped. A
    reply with several footers holds several answers, such as one the agent gave again; the last is kept. A footer's
    list that runs into the next answer, as in "a; b> The next answer", ends at the ">"."""
    lines = _lines(text)
    answers: list[tuple[str, list[str]]] = []
    current: list[str] = []
    runs_on = False  # the current answer began on the footer line before it
    i = 0
    while i < len(lines):
        found = footer.match(lines[i])
        i += 1
        if not found:
            current.append(lines[i - 1])
            continue
        inline, after = (RUNS_ON.split(found.group("inline") or "", 1) + [""])[:2]
        listed = [inline]
        if not inline.strip() and not after.strip():
            while i < len(lines) and not lines[i].strip():
                i += 1
            start = i
            while i < len(lines) and lines[i].strip():
                i += 1
            listed = lines[start:i]
        answers.append(("\n".join(current).strip(), [s for line in listed for s in split_skills(line)]))
        current, runs_on = ([after.strip()], True) if after.strip() else ([], False)
    rest = "\n".join(current).strip()
    if not answers:
        return rest, None, []
    notes = []
    if rest and runs_on:
        answers.append((rest, []))
    elif rest:
        dropped = sum(bool(x.strip()) for x in _lines(rest))
        notes.append(f"dropped {dropped} line{'s' * (dropped != 1)} after the last {words!r} footer: {_clip(rest)}")
    content, skills = answers[-1]
    if len(answers) > 1:
        notes.append(f"the reply holds {len(answers)} answers; kept the last"
                     + ("" if skills else f", which lists no skills: the {words!r} footer before it was the first's"))
    return content, skills, notes


def parse_transcript(text: str, prompt: str, marker: str = "You said",
                     words: str = "Skills used") -> tuple[list[dict], list[str]]:
    """A transcript file as messages, the first being `prompt`, with notes on what was dropped. The file starts with
    the agent's reply to the prompt; each `marker` line starts a message from the tester, which runs to the next
    blank line, and the agent's reply follows. A file that starts with a marker line starts with the tester's
    message, which takes the prompt's place."""
    footer = footer_pattern(words)
    segments: list[list[str]] = [[]]
    for line in _lines(text.lstrip("\ufeff")):
        if line.strip().lower() == marker.strip().lower():
            segments.append([])
        else:
            segments[-1].append(line.rstrip())
    first, *said = segments
    starts_with_tester = bool(said) and not any(x.strip() for x in first)
    messages: list[dict] = [] if starts_with_tester else [{"role": "user", "content": prompt}]
    notes: list[str] = []

    def reply(part: list[str]) -> None:
        content, skills, found = split_answers("\n".join(part).strip(), footer, words)
        messages.append({"role": "assistant", "content": content, **({"skills": skills} if skills else {})})
        notes.extend(found)

    if not starts_with_tester:
        reply(first)
    for part in said:
        start = next((n for n, x in enumerate(part) if x.strip()), len(part))
        end = next((n for n in range(start, len(part)) if not part[n].strip()), len(part))
        messages.append({"role": "user", "content": "\n".join(part[start:end]).strip()})
        if any(x.strip() for x in part[end:]):
            reply(part[end:])
    if starts_with_tester and " ".join(messages[0]["content"].split()) != " ".join(prompt.split()):
        notes.append("the transcript starts with a message from the tester that isn't the sheet's prompt; it's kept "
                     "as the first message")
    return messages, notes


def _compact(value: dict) -> dict:
    return {k: v for k, v in value.items() if v not in (None, "", [], {})}


def build_case(cells: dict[str, object], *, row: int, sheet: str, transcripts: Path, name: str = "response{id}.txt",
               id_prefix: str = "", marker: str = "You said",
               words: str = "Skills used") -> tuple[dict | None, list[str]]:
    """A row as a transcript, with the problems that keep it out; None if there's no transcript to read."""
    text = {k: cell_text(v) for k, v in cells.items()}
    if not text.get("id"):
        return None, ["no id"]
    if not text.get("prompt"):
        return None, ["no prompt"]
    file = transcripts / name.format(id=text["id"])
    try:
        recorded = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, [f"no transcript {file}"]
    except (OSError, UnicodeDecodeError) as e:
        return None, [f"cannot read {file}: {e}"]
    if not recorded.strip():
        return None, [f"the transcript {file.name} is empty"]
    messages, notes = parse_transcript(recorded, text["prompt"], marker, words)

    problems = []
    verdict, status, findings = parse_status(text.get("status", ""))
    if status and not verdict:
        problems.append(f"status {status!r} isn't a grade: start it with Correct, Partially correct or Incorrect")
    try:
        score = parse_score(cells.get("score"))
    except ValueError as e:
        score = None
        notes.append(f"{e}: left out")
    actual, routing_notes = parse_actual_skills(text.get("actual_skills", ""))
    notes += routing_notes
    grade = {}
    if verdict:
        grade = _compact({"verdict": verdict, "status": status, "score": score, "color": text.get("color"),
                          "findings": findings, "comments": text.get("comments"), **actual})
    elif not status and any((score, text.get("color"), text.get("comments"), actual)):
        notes.append("no status, so the grader's score, color, comments and skills are left out")
    stem = file.stem.lower() + "-"
    attachments = sorted(p.name for p in file.parent.iterdir() if p.is_file() and p.name.lower().startswith(stem))
    case = _compact({
        "transcript_id": id_prefix + text["id"], "category": text.get("category"), "messages": messages,
        "rubric": parse_rubric(text["rubric"]) if text.get("rubric") else None,
        "expected_skills": parse_expected_skills(text["expected_skills"]) if text.get("expected_skills") else None,
        "human_grade": grade, "attachments": attachments,
        "source": {"sheet": sheet, "row": row, "transcript": file.name}, "import_notes": list(dict.fromkeys(notes))})
    return case, problems + case_problems("transcript", case)


def import_sheet(path: Path, *, sheet: str | None = None, transcripts: Path | None = None,
                 name: str = "response{id}.txt", columns: dict[str, str] | None = None, id_prefix: str = "",
                 marker: str = "You said", words: str = "Skills used") -> tuple[list[dict], list[str], int]:
    """The transcripts of a sheet's rows, the problems of the rows left out (each starting "row N"), and the number
    of rows read. Raises SetupError if the sheet, its columns or the transcripts' folder can't be used."""
    rows = [(n, cells) for n, cells in read_sheet(path, sheet) if any(cell_text(c) for c in cells)]
    if not rows:
        raise SetupError(f"{path.name} is empty")
    (_, header), *rows = rows
    found = find_columns([cell_text(h) for h in header], columns or {})
    folder = transcripts or path.parent
    if not folder.is_dir():
        raise SetupError(f"no transcripts folder {folder}")
    cases, problems, seen = [], [], set()
    for n, cells in rows:
        values = {field: cells[i] if i < len(cells) else None for field, i in found.items()}
        case, row_problems = build_case(values, row=n, sheet=path.name, transcripts=folder, name=name,
                                        id_prefix=id_prefix, marker=marker, words=words)
        if case and case["transcript_id"] in seen:
            row_problems.append(f"duplicate id {case['transcript_id']!r}")
        if case and not row_problems:
            seen.add(case["transcript_id"])
            cases.append(case)
        label = f"row {n}" + (f" ({id_prefix}{cell_text(values['id'])})" if cell_text(values["id"]) else "")
        problems += [f"{label}: {p}" for p in row_problems]
    return cases, problems, len(rows)


def jsonl_line(case: dict) -> str:
    """A case as a JSONL line that keeps non-ASCII text readable."""
    line = json.dumps(case, ensure_ascii=False)
    for char, escaped in LINE_BREAKS.items():
        line = line.replace(char, escaped)
    return line + "\n"


def git_ignored(path: Path) -> bool | None:
    """Whether git ignores `path`; None outside a git work tree or when git can't tell."""
    try:
        done = subprocess.run(["git", "check-ignore", "-q", "--", path.name], cwd=path.parent, capture_output=True,
                              timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: True, 1: False}.get(done.returncode)


def column_override(text: str) -> tuple[str, str]:
    field, sep, header = text.partition("=")
    if not sep or field.strip() not in FIELDS or not header.strip():
        raise argparse.ArgumentTypeError(f"expected FIELD=HEADER, FIELD one of {', '.join(FIELDS)}; not {text!r}")
    return field.strip(), header.strip()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a client's text may not fit the console's code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file", type=Path, metavar="SHEET",
                    help="the .xlsx or .csv sheet: a header row, then a row per prompt")
    ap.add_argument("--sheet", help="the worksheet of an .xlsx file (default: the first)")
    ap.add_argument("--transcripts", type=Path, metavar="DIR", help="the transcripts' folder (default: the sheet's)")
    ap.add_argument("--name", default="response{id}.txt",
                    help="a row's transcript file, {id} being its id (default: response{id}.txt)")
    ap.add_argument("--column", type=column_override, action="append", default=[], metavar="FIELD=HEADER",
                    help="the column of a field whose header the importer doesn't know, such as id=Test No")
    ap.add_argument("--id-prefix", default="", help="put before each id, such as P for P1, P2 (default: none)")
    ap.add_argument("--user-marker", default="You said",
                    help="the line that starts a message from the tester (default: You said)")
    ap.add_argument("--footer", default="Skills used",
                    help="the words that start the footer listing the skills a reply used (default: Skills used)")
    ap.add_argument("--out", type=Path, help="the JSONL file to write (default: <sheet>.jsonl next to the sheet)")
    args = ap.parse_args(argv)
    try:
        named = args.name.format(id="1") != args.name.format(id="2")
    except (KeyError, IndexError, ValueError):
        named = False
    if not named:
        print(f"error: --name {args.name!r} needs {{id}} and no other braces, such as response{{id}}.txt",
              file=sys.stderr)
        return 2
    try:
        if not args.file.is_file():
            raise SetupError(f"no file {args.file}")
        cases, problems, total = import_sheet(
            args.file, sheet=args.sheet, transcripts=args.transcripts, name=args.name, columns=dict(args.column),
            id_prefix=args.id_prefix, marker=args.user_marker, words=args.footer)
    except SetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    for p in problems:
        print(p, file=sys.stderr)
    for c in cases:
        for note in c.get("import_notes") or []:
            print(f"note: row {c['source']['row']} ({c['transcript_id']}): {note}")
    if not cases:
        print(f"Imported none of the {total} rows of {args.file.name}", file=sys.stderr)
        return 1
    out = args.out or args.file.with_suffix(".jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.writelines(map(jsonl_line, cases))
    graded = sum("human_grade" in c for c in cases)
    noted = sum("import_notes" in c for c in cases)
    print(f"Imported {len(cases)} of {total} rows of {args.file.name} into {out}: {graded} graded, {noted} with "
          "import notes" + (f"; left out {total - len(cases)}" if len(cases) < total else ""))
    if git_ignored(out.resolve()) is False:
        print(f"warning: git doesn't ignore {out}. Transcripts of real evals are client data: unless these are "
              "synthetic, write them to a folder listed in .gitignore.", file=sys.stderr)
    return 0 if len(cases) == total else 1


if __name__ == "__main__":
    sys.exit(main())
