import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("import_manual_evals", ROOT / "scripts" / "import_manual_evals.py")
importer = importlib.util.module_from_spec(spec)
sys.modules["import_manual_evals"] = importer
spec.loader.exec_module(importer)

EXAMPLE = ROOT / "data" / "manual-evals" / "example"
COLUMNS = ("--column", "id=Test No", "--column", "status=Result")


def jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class CellTests(unittest.TestCase):
    def test_cells_are_read_as_text(self):
        self.assertEqual([importer.cell_text(v) for v in (None, 2.0, 2.5, " a  \r\nb_x000D_\n")],
                         ["", "2", "2.5", "a\nb"])

    def test_a_rubric_is_split_into_its_sections(self):
        rubric = importer.parse_rubric(
            "Gives the price\nA GOOD ANSWER\n• Says when the quote is\n  from\n- Names the ticker\n"
            "**EVIDENCE:** the quote\nOK: rounding to cents\nRED FLAGS\n1. A made-up price\n2) A stale quote")
        self.assertEqual(rubric, {"good_answer": ["Gives the price", "Says when the quote is from", "Names the ticker"],
                                  "evidence": ["the quote"], "acceptable": ["rounding to cents"],
                                  "red_flags": ["A made-up price", "A stale quote"]})

    def test_expected_skills_are_groups_of_alternatives_all_needed(self):
        parse = importer.parse_expected_skills
        self.assertEqual(parse("get_customer → get_quote")["all"], [["get_customer"], ["get_quote"]])
        self.assertEqual(parse("a · b (or c) and d; e / f")["all"], [["a"], ["b", "c"], ["d"], ["e", "f"]])
        self.assertEqual(parse("x or y (+ get_quote for listed ones; get_news optional)"),
                         {"text": "x or y (+ get_quote for listed ones; get_news optional)", "all": [["x", "y"]],
                          "optional": ["get_quote", "get_news"]})
        self.assertEqual(parse("get_market_conditions (once per industry (twice for retail))")["all"],
                         [["get_market_conditions"]])
        for text in ("None", " n/a ", "(any)"):
            self.assertIsNone(parse(text), text)

    def test_actual_skills_say_which_skills_ran_and_how_the_request_was_routed(self):
        parse = importer.parse_actual_skills
        self.assertEqual(parse("get_customer, get_quote (+ get_news; get_filings)\nrouting-check\n"
                               "Routing: Partial — looked up healthcare only"),
                         ({"skills_used": ["get_customer", "get_quote", "routing-check"],
                           "supporting_skills": ["get_news", "get_filings"], "routing": "partial",
                           "routing_note": "looked up healthcare only"}, []))
        self.assertEqual(parse("None\nRouting: Yes (asked which customer first)"),
                         ({"routing": "yes", "routing_note": "asked which customer first"}, []))
        self.assertEqual(parse("Routing - no"), ({"routing": "no"}, []))
        self.assertEqual(parse("get_customer\nRouting: unclear"),
                         ({"skills_used": ["get_customer"]},
                          ["routing not read (expected Routing: Yes, Partial or No): Routing: unclear"]))

    def test_a_status_starts_with_the_grade_and_a_score_is_a_whole_number_from_1_to_5(self):
        for text, expected in (
                ("Partially correct\n• Healthcare figures are right\n• No retail outlook",
                 ("partial", "Partially correct", ["Healthcare figures are right", "No retail outlook"])),
                ("Not correct.", ("fail", "Not correct", [])),
                ("PASS - minor wording issues", ("pass", "PASS - minor wording issues", [])),
                ("Correctness unclear", (None, "Correctness unclear", [])),
                ("", (None, "", []))):
            self.assertEqual(importer.parse_status(text), expected, text)
        self.assertEqual([importer.parse_score(v) for v in (5, 4.0, " 3 ", None, "")], [5, 4, 3, None, None])
        for bad in (0, 6, 3.5, "high", True):
            with self.assertRaisesRegex(ValueError, "isn't a whole number from 1 to 5"):
                importer.parse_score(bad)


class TranscriptTests(unittest.TestCase):
    def parse(self, text, prompt="What's CTSO trading at?"):
        return importer.parse_transcript(text, prompt)

    def test_a_footers_skills_are_kept_apart_and_what_follows_the_last_footer_is_dropped(self):
        self.assertEqual(self.parse("At $84.12.\n\nSkills used: get_customer; get_quote\n\nContoso CRM\nQuotes API"),
                         ([{"role": "user", "content": "What's CTSO trading at?"},
                           {"role": "assistant", "content": "At $84.12.", "skills": ["get_customer", "get_quote"]}],
                          ["dropped 2 lines after the last 'Skills used' footer: Contoso CRM Quotes API"]))
        self.assertEqual(self.parse("At $84.12.\n__Skills used__\n\nget_customer, get_quote\n")[0][1],
                         {"role": "assistant", "content": "At $84.12.", "skills": ["get_customer", "get_quote"]})
        self.assertEqual(self.parse("At $84.12, with no footer.\n"),
                         ([{"role": "user", "content": "What's CTSO trading at?"},
                           {"role": "assistant", "content": "At $84.12, with no footer."}], []))

    def test_a_reply_that_holds_several_answers_keeps_the_last(self):
        messages, notes = self.parse("At $84.\nSkills used: get_quote\n"
                                     "At $84.12.\nSkills used: get_customer; get_quote")
        self.assertEqual((messages[1:], notes),
                         ([{"role": "assistant", "content": "At $84.12.", "skills": ["get_customer", "get_quote"]}],
                          ["the reply holds 2 answers; kept the last"]))
        # A footer's list that runs into the next answer ends at the ">"; that answer has no footer of its own.
        messages, notes = self.parse("At $84.\nSkills used: get_customer; get_quote> At $84.12.\nUp 1%.")
        self.assertEqual((messages[1:], notes),
                         ([{"role": "assistant", "content": "At $84.12.\nUp 1%."}],
                          ["the reply holds 2 answers; kept the last, which lists no skills: the 'Skills used' footer "
                           "before it was the first's"]))

    def test_you_said_starts_a_message_from_the_tester(self):
        messages, notes = self.parse("Which customer?\n\nYou said\nContoso\nManufacturing\n\n"
                                     "Contoso trades at $84.12.\nSkills used: get_customer, get_quote\n",
                                     "What's my customer's share price?")
        self.assertEqual((messages, notes), ([
            {"role": "user", "content": "What's my customer's share price?"},
            {"role": "assistant", "content": "Which customer?"},
            {"role": "user", "content": "Contoso\nManufacturing"},
            {"role": "assistant", "content": "Contoso trades at $84.12.", "skills": ["get_customer", "get_quote"]}],
            []))
        # A transcript that starts with the tester's message starts the conversation with it.
        self.assertEqual(self.parse("you said\nWhat is CTSO at?\n\nAt $84.12."),
                         ([{"role": "user", "content": "What is CTSO at?"},
                           {"role": "assistant", "content": "At $84.12."}],
                          ["the transcript starts with a message from the tester that isn't the sheet's prompt; it's "
                           "kept as the first message"]))
        self.assertEqual(self.parse("You said\nWhat's CTSO  trading at?\n\nAt $84.12.")[1], [])


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def csv_sheet(self) -> Path:
        self.write("response1.txt", "At $84.12.")
        self.write("response2.txt", "Down 2.3%.")
        return self.write("sheet.csv", "Test No,Question,Result\n1,What's CTSO at?,Correct\n"
                                       "2,How is energy doing?,Pass\n")

    def main(self, *argv, ignored=True):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(importer, "git_ignored", return_value=ignored), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                code = importer.main([str(a) for a in argv])
            except SystemExit as stop:  # argparse rejected the arguments
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def test_an_xlsx_sheets_rows_become_transcripts_and_rows_with_problems_are_left_out(self):
        book = openpyxl.Workbook()
        book.active.title = "Grades"
        book.active.append(["Prompt#", "Prompt", "Notes", "Evaluation Status", "Overall Score"])
        for row in ([1, "What's CTSO at?", "ok", "Correct", 5],
                    [2.0, "How is energy doing?", None, "Partially correct\n• No driver", "high"],
                    [None] * 5,
                    [3, "Tailspin's market cap?", None, "Maybe", 2],
                    [4, "Who is C1?", None, "Correct", 5],
                    [1, "What's CTSO at, again?", None, "Correct", 5],
                    [5, "How is retail doing?", None, None, 4]):
            book.active.append(row)
        book.save(self.dir / "grades.xlsx")
        for n, text in ((1, "At $84.12.\nSkills used: get_quote"), (2, "Energy is down 2.3%."), (3, "About $1.2B."),
                        (5, "Retail is neutral.")):
            self.write(f"response{n}.txt", text)
        for name in ("response2-chart.png", "response20-chart.png"):
            (self.dir / name).write_bytes(b"png")
        cases, problems, total = importer.import_sheet(self.dir / "grades.xlsx", id_prefix="P")
        self.assertEqual((total, [c["transcript_id"] for c in cases]), (6, ["P1", "P2", "P5"]))
        self.assertEqual(cases[0]["human_grade"], {"verdict": "pass", "status": "Correct", "score": 5})
        self.assertEqual(cases[1], {
            "transcript_id": "P2", "messages": [{"role": "user", "content": "How is energy doing?"},
                                                {"role": "assistant", "content": "Energy is down 2.3%."}],
            "human_grade": {"verdict": "partial", "status": "Partially correct", "findings": ["No driver"]},
            "attachments": ["response2-chart.png"],
            "source": {"sheet": "grades.xlsx", "row": 3, "transcript": "response2.txt"},
            "import_notes": ["score 'high' isn't a whole number from 1 to 5: left out"]})
        self.assertNotIn("human_grade", cases[2])
        self.assertEqual(cases[2]["import_notes"],
                         ["no status, so the grader's score, color, comments and skills are left out"])
        self.assertEqual([p.split(": ")[0] for p in problems], ["row 5 (P3)", "row 6 (P4)", "row 7 (P1)"])
        self.assertIn("status 'Maybe' isn't a grade", problems[0])
        self.assertIn("no transcript", problems[1])
        self.assertTrue(problems[2].endswith("duplicate id 'P1'"), problems[2])
        with self.assertRaisesRegex(importer.SetupError, "grades.xlsx has no sheet 'Nope'; it has Grades"):
            importer.import_sheet(self.dir / "grades.xlsx", sheet="Nope")

    def test_columns_are_found_by_their_header_or_by_the_header_named(self):
        self.assertEqual(importer.find_columns(["Prompt#", "Prompt", "Expected Skills to be used", "COLOUR"], {}),
                         {"id": 0, "prompt": 1, "expected_skills": 2, "color": 3})
        self.assertEqual(importer.find_columns(["Test No", "Question", "Result"],
                                               {"id": "test no", "status": "Result"}),
                         {"id": 0, "prompt": 1, "status": 2})

    def test_main_writes_the_transcripts_and_exits_1_when_rows_are_left_out(self):
        sheet, out = self.csv_sheet(), self.dir / "sheet.jsonl"
        code, stdout, err = self.main(sheet, *COLUMNS, ignored=False)
        self.assertEqual((code, stdout),
                         (0, f"Imported 2 of 2 rows of sheet.csv into {out}: 2 graded, 0 with import notes\n"))
        self.assertIn(f"warning: git doesn't ignore {out}.", err)
        self.assertEqual([c["transcript_id"] for c in jsonl(out)], ["1", "2"])

        (self.dir / "response2.txt").unlink()
        some = self.dir / "out" / "some.jsonl"
        code, stdout, err = self.main(sheet, *COLUMNS, "--out", some)
        self.assertEqual(code, 1)
        self.assertTrue(stdout.endswith(": 1 graded, 0 with import notes; left out 1\n"), stdout)
        self.assertIn("row 3 (2): no transcript", err)
        self.assertNotIn("warning", err)
        self.assertEqual([c["transcript_id"] for c in jsonl(some)], ["1"])

        (self.dir / "response1.txt").unlink()
        code, _, err = self.main(sheet, *COLUMNS, "--out", self.dir / "none.jsonl")
        self.assertEqual(code, 1)
        self.assertIn("Imported none of the 2 rows of sheet.csv", err)
        self.assertFalse((self.dir / "none.jsonl").exists())

    def test_setup_errors_exit_2(self):
        sheet = self.csv_sheet()
        for argv, error in (
                ((self.dir / "none.csv",), "error: no file"),
                ((sheet,), "error: the sheet has no id column"),
                ((sheet, "--column", "id=Test"), "error: --column id=Test: the sheet has no such column"),
                ((sheet, "--column", "grade=Result"), "expected FIELD=HEADER"),
                ((sheet, *COLUMNS, "--name", "response.txt"), "error: --name 'response.txt' needs {id}"),
                ((sheet, *COLUMNS, "--name", "{id}-{n}.txt"), "needs {id} and no other braces"),
                ((sheet, *COLUMNS, "--sheet", "Grades"), "error: --sheet goes with an .xlsx file"),
                ((sheet, *COLUMNS, "--transcripts", self.dir / "none"), "error: no transcripts folder"),
                ((self.dir / "response1.txt",), "error: response1.txt: expected an .xlsx or .csv file")):
            with self.subTest(argv=argv):
                code, stdout, err = self.main(*argv)
                self.assertEqual((code, stdout), (2, ""))
                self.assertIn(error, err)
        self.assertEqual(list(self.dir.glob("*.jsonl")), [])

    def test_the_example_imports_to_the_tracked_transcripts(self):
        code, stdout, err = self.main(EXAMPLE / "manual-evals.csv", "--out", self.dir / "example.jsonl")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("note: row 5 (4): dropped 1 line after the last 'Skills used' footer: Contoso CRM\n", stdout)
        self.assertEqual(jsonl(self.dir / "example.jsonl"), jsonl(ROOT / "data" / "transcripts" / "example.jsonl"))

    def test_jsonl_lines_keep_text_readable_and_escape_what_would_split_a_line(self):
        case = {"content": "Café\u2028naïve\x85x"}
        line = importer.jsonl_line(case)
        self.assertEqual(line, '{"content": "Café\\u2028naïve\\u0085x"}\n')
        self.assertEqual(json.loads(line), case)


if __name__ == "__main__":
    unittest.main()
