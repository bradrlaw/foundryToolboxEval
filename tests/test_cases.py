import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals.cases import (ROOT, CaseError, caller_fields, check_files, detect_kind, expand_caller, expand_paths,
                         fill_caller, load_cases)


def problems_for(kind: str, *records: dict) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cases.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        return check_files([path], kind)[1]


def call(**kw):
    return {"case_id": "c1", "category": "x", "tool": "t", "arguments": {}, **kw}


def turn(**kw):
    return {"conversation_id": "c", "turn_number": 1, "user_message": "hi", "expected_tool_calls": [],
            "pass_criteria": "tool_called_correctly", "category": "x", **kw}


class DataFileTests(unittest.TestCase):
    def test_all_repo_case_files_are_valid(self):
        files = sorted((ROOT / "data").rglob("*.jsonl"))
        self.assertTrue(files)
        cases, problems = check_files(files)
        self.assertEqual(problems, [])
        self.assertEqual(set(cases), {"tool", "agent", "calibration", "transcript"})


class ToolCaseTests(unittest.TestCase):
    def test_valid_call(self):
        self.assertEqual(problems_for("tool", call(expect_error="protocol")), [])

    def test_kind_requirements(self):
        self.assertIn("'tool' is a required property", problems_for("tool", {"case_id": "a", "category": "x"})[0])
        self.assertIn("'expect_tools'", problems_for("tool", {"case_id": "a", "category": "x", "kind": "list"})[0])
        self.assertIn("'token'", problems_for("tool", {"case_id": "a", "category": "x", "kind": "auth", "expect_status": 401})[0])

    def test_fields_the_kind_ignores_are_flagged(self):
        p = problems_for("tool", {"case_id": "a", "category": "x", "kind": "list", "expect_tools": ["t"], "assertions": []})
        self.assertEqual(len(p), 1)
        self.assertIn("$.assertions: not used by kind 'list'", p[0])

    def test_assertion_rules(self):
        self.assertIn("is not of type 'string'", problems_for("tool", call(assertions=[{"type": "contains", "value": 5}]))[0])
        self.assertIn("is not a 'regex'", problems_for("tool", call(assertions=[{"type": "regex", "pattern": "("}]))[0])
        self.assertIn("does not match", problems_for("tool", call(assertions=[{"type": "json_path_exists", "path": "ticker"}]))[0])
        self.assertIn("not used by assertion type 'contains'", problems_for("tool", call(assertions=[{"type": "contains", "value": "a", "path": "$.a"}]))[0])
        self.assertIn("invalid JSON Schema", problems_for("tool", call(assertions=[{"type": "schema", "schema": {"type": "nope"}}]))[0])

    def test_expect_error_values(self):
        self.assertIn("is not one of", problems_for("tool", call(expect_error="any"))[0])

    def test_duplicate_case_ids(self):
        p = problems_for("tool", call(), call())
        self.assertEqual(len(p), 1)
        self.assertIn("duplicate case_id 'c1'", p[0])

    def test_invalid_json_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.jsonl"
            path.write_text("{not json}\n", encoding="utf-8")
            self.assertIn("invalid JSON", check_files([path], "tool")[1][0])

    def test_a_file_that_is_not_utf8_is_a_problem_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.jsonl"
            path.write_bytes(json.dumps(call(tool="caf\xe9"), ensure_ascii=False).encode("cp1252"))
            cases, problems = check_files([path], "tool")
        self.assertEqual(cases, {})
        self.assertEqual(len(problems), 1)
        self.assertIn("cannot read: 'utf-8' codec can't decode", problems[0])


class AgentCaseTests(unittest.TestCase):
    def test_valid_turn(self):
        self.assertEqual(problems_for("agent", turn(pass_criteria="both", expected_response_pattern="x")), [])

    def test_response_criteria_need_a_pattern(self):
        self.assertIn("expected_response_pattern", problems_for("agent", turn(pass_criteria="both"))[0])

    def test_settings_the_criteria_ignore_are_flagged(self):
        self.assertIn("ignored unless", problems_for("agent", turn(expected_response_pattern="x"))[0])
        p = problems_for("agent", turn(pass_criteria="response_matches", expected_response_pattern="x",
                                       expected_tool_calls=[{"tool": "t", "params": {}}]))
        self.assertIn("ignored when pass_criteria is response_matches", p[0])

    def test_conflicts_and_regex_params(self):
        p = problems_for("agent", turn(expected_tool_calls=[{"tool": "t", "params": {"a": "re:("}}], must_not_call=["t"]))
        self.assertEqual(len(p), 2)
        self.assertTrue(any("also an expected call" in x for x in p))
        self.assertTrue(any("invalid regex" in x for x in p))

    def test_max_tool_calls_below_the_expected_calls_is_flagged(self):
        two = [{"tool": "t", "params": {}}, {"tool": "u", "params": {}}]
        self.assertEqual(problems_for("agent", turn(expected_tool_calls=two, max_tool_calls=2)), [])
        p = problems_for("agent", turn(expected_tool_calls=two, max_tool_calls=1))
        self.assertEqual(len(p), 1)
        self.assertIn("$.max_tool_calls: 1 is fewer than the 2 expected calls, so the turn can't pass", p[0])

    def test_duplicate_turns_and_gaps(self):
        self.assertIn("duplicate conversation turn", problems_for("agent", turn(), turn())[0])
        self.assertIn("number them 1..2", problems_for("agent", turn(), turn(turn_number=3))[0])

    def test_invalid_turn_still_counts_for_turn_order(self):
        p = problems_for("agent", turn(pass_criteria="both"), turn(turn_number=2))
        self.assertEqual(len(p), 1)
        self.assertIn("expected_response_pattern", p[0])

    def test_load_cases_raises_with_every_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.jsonl"
            path.write_text(json.dumps(turn(pass_criteria="both")) + "\n" + json.dumps(turn(turn_number=2)), encoding="utf-8")
            with self.assertRaises(CaseError) as ctx:
                load_cases([path], "agent")
            self.assertEqual(len(ctx.exception.problems), 1)


class CalibrationCaseTests(unittest.TestCase):
    CASE = {"case": "k1", "expect": {"tool_use": "pass"}, "query": [{"role": "user", "content": "hi"}],
            "response": [{"role": "assistant", "content": "hello"}], "tool_definitions": []}

    def test_verdicts_and_duplicate_cases(self):
        self.assertEqual(problems_for("calibration", self.CASE), [])
        self.assertIn("is not one of ['pass', 'fail']",
                      problems_for("calibration", {**self.CASE, "expect": {"tool_use": "maybe"}})[0])
        self.assertIn("is not one of ['tool_use', 'grounded_adherence']",
                      problems_for("calibration", {**self.CASE, "expect": {"task_adherence": "pass"}})[0])
        p = problems_for("calibration", self.CASE, self.CASE)
        self.assertEqual(len(p), 1)
        self.assertIn("duplicate case 'k1'", p[0])


class TranscriptCaseTests(unittest.TestCase):
    @staticmethod
    def transcript(*roles: str, **kw) -> dict:
        return {"transcript_id": "t1", "messages": [{"role": r, "content": f"{r} {i}"} for i, r in enumerate(roles)],
                **kw}

    def test_valid_transcript(self):
        case = self.transcript("user", "assistant", "user", "assistant", rubric={"red_flags": ["made-up numbers"]},
                               human_grade={"verdict": "partial", "score": 3})
        case["messages"][-1]["skills"] = ["get_stock_quote"]
        self.assertEqual(problems_for("transcript", case), [])

    def test_messages_take_turns_from_the_users_to_the_judged_reply(self):
        self.assertIn("must take turns", problems_for("transcript", self.transcript("user", "user", "assistant"))[0])
        self.assertIn("end with the assistant reply that's judged",
                      problems_for("transcript", self.transcript("user", "assistant", "user"))[0])
        self.assertIn("start with the user's message",
                      problems_for("transcript", self.transcript("assistant", "user"))[0])

    def test_only_assistant_messages_report_skills(self):
        case = self.transcript("user", "assistant")
        case["messages"][0]["skills"] = ["x"]
        p = problems_for("transcript", case)
        self.assertEqual(len(p), 1)
        self.assertIn("$.messages[0].skills: only an assistant message reports skills", p[0])

    def test_grades_and_duplicate_ids(self):
        bad_verdict = self.transcript("user", "assistant", human_grade={"verdict": "ok"})
        self.assertIn("is not one of ['pass', 'partial', 'fail']", problems_for("transcript", bad_verdict)[0])
        bad_score = self.transcript("user", "assistant", human_grade={"verdict": "pass", "score": 6})
        self.assertIn("is greater than the maximum of 5", problems_for("transcript", bad_score)[0])
        p = problems_for("transcript", self.transcript("user", "assistant"), self.transcript("user", "assistant"))
        self.assertEqual(len(p), 1)
        self.assertIn("duplicate transcript_id 't1'", p[0])


class PlaceholderTests(unittest.TestCase):
    def test_unknown_fields_are_flagged(self):
        problems = problems_for("tool", call(arguments={"id": "{{caller.email}}"}))
        self.assertEqual(len(problems), 1)
        self.assertIn("$.arguments.id: unknown placeholder {{caller.email}}", problems[0])
        self.assertEqual(problems_for("agent", turn(user_message="I am {{ caller.name }}")), [])

    def test_regex_fields_get_escaped_values_and_others_plain(self):
        caller = {"name": "Ada (Admin)", "oid": "o-1"}
        tool_case = call(arguments={"q": "{{caller.name}}"}, assertions=[
            {"type": "regex", "pattern": '"name":\\s*"{{caller.name}}"'},
            {"type": "json_path_equals", "path": "$.oid", "value": "{{caller.oid}}"},
            {"type": "schema", "schema": {"properties": {"name": {"const": "{{caller.name}}"}}}},
        ])
        agent_case = turn(user_message="hi {{caller.name}}", pass_criteria="both",
                          expected_response_pattern="{{caller.name}}", response_must_not_match="not {{caller.oid}}",
                          expected_tool_calls=[{"tool": "t", "params": {"a": "re:^{{caller.name}}$", "b": "{{caller.name}}"}}])
        self.assertEqual(caller_fields([tool_case, agent_case]), {"name", "oid"})
        t, a = expand_caller([tool_case, agent_case], caller)
        self.assertEqual(t["arguments"], {"q": "Ada (Admin)"})
        self.assertEqual(t["assertions"][0]["pattern"], '"name":\\s*"Ada\\ \\(Admin\\)"')
        self.assertEqual(t["assertions"][1]["value"], "o-1")
        self.assertEqual(t["assertions"][2]["schema"]["properties"]["name"]["const"], "Ada (Admin)")
        self.assertEqual((a["user_message"], a["expected_response_pattern"], a["response_must_not_match"]),
                         ("hi Ada (Admin)", "Ada\\ \\(Admin\\)", "not o\\-1"))
        self.assertEqual(a["expected_tool_calls"][0]["params"], {"a": "re:^Ada\\ \\(Admin\\)$", "b": "Ada (Admin)"})
        self.assertEqual(tool_case["arguments"], {"q": "{{caller.name}}"})  # the originals are untouched

    def test_fill_caller_reads_claims_only_when_needed(self):
        get = mock.Mock(return_value={"oid": "o-1"})
        plain = [call()]
        self.assertIs(fill_caller(plain, get), plain)
        get.assert_not_called()
        self.assertEqual(fill_caller([call(arguments={"id": "{{caller.oid}}"})], get)[0]["arguments"], {"id": "o-1"})
        with self.assertRaises(CaseError) as ctx:
            fill_caller([call(arguments={"n": "{{caller.name}}", "u": "{{caller.username}}"})], get)
        self.assertEqual(ctx.exception.problems, [
            "{{caller.name}}: no matching claim in the signed-in user's token",
            "{{caller.username}}: no matching claim in the signed-in user's token",
        ])


class KindDetectionTests(unittest.TestCase):
    def test_detect_kind_by_folder_then_content(self):
        self.assertEqual(detect_kind(ROOT / "data" / "tool-tests" / "x.jsonl"), "tool")
        self.assertEqual(detect_kind(ROOT / "data" / "agent-evals" / "x.jsonl"), "agent")
        self.assertEqual(detect_kind(ROOT / "data" / "evaluator-calibration" / "x.jsonl"), "calibration")
        self.assertEqual(detect_kind(ROOT / "data" / "transcripts" / "x.jsonl"), "transcript")
        self.assertEqual(detect_kind(Path("elsewhere/x.jsonl"), {"conversation_id": "c"}), "agent")
        self.assertEqual(detect_kind(Path("elsewhere/x.jsonl"), {"case_id": "c"}), "tool")
        self.assertEqual(detect_kind(Path("elsewhere/x.jsonl"), {"case": "c", "expect": {}}), "calibration")
        self.assertEqual(detect_kind(Path("elsewhere/x.jsonl"), {"transcript_id": "t", "messages": []}), "transcript")
        self.assertIsNone(detect_kind(Path("elsewhere/x.jsonl"), {}))

    def test_expand_paths_globs(self):
        files = expand_paths([ROOT / "data" / "tool-tests" / "*.jsonl"])
        self.assertTrue(files)
        self.assertTrue(all(f.suffix == ".jsonl" for f in files))
        self.assertEqual({detect_kind(f) for f in expand_paths([ROOT / "data" / "**" / "*.jsonl"])},
                         {"tool", "agent", "calibration", "transcript"})
        self.assertEqual(expand_paths(["missing.jsonl"]), [Path("missing.jsonl")])


if __name__ == "__main__":
    unittest.main()
