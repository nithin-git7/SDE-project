import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from server import Handler, make_server
from service import Service, load


class ToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.log = Path(tmp.name) / "actions_log.jsonl"
        cls.server = make_server(0, Service(cls.log))
        cls.addClassCleanup(cls.server.server_close)
        cls.enterClassContext(patch.object(Handler, "log_message", lambda *args: None))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)

    def request(self, path, body=None, status=200):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            conn.request(
                "GET" if body is None else "POST", path, body, {"Content-Type": "application/json"}
            )
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            return json.loads(response.read())
        finally:
            conn.close()

    def setUp(self):
        self.assertTrue(self.request("/reset", "")["ok"])

    def call(self, tool, caller="ST001", role=None, **args):
        role = role or {"S": "teen", "C": "coach", "P": "parent"}[caller[0]]
        body = {"caller_id": caller, "role": role, "args": args}
        return self.request("/tools/" + tool, json.dumps(body))

    def success(self, *args, **kwargs):
        result = self.call(*args, **kwargs)
        self.assertTrue(result["ok"], result)
        return result["data"]

    def refused(self, code, *args, **kwargs):
        before = self.log.read_bytes()
        result = self.call(*args, **kwargs)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], code)
        self.assertTrue(result["error"]["message"])
        self.assertEqual(before, self.log.read_bytes())

    def test_examples_and_catalog(self):
        catalog = {t["name"]: t for t in self.request("/tools")}
        samples = load("sample_calls")
        self.assertEqual(set(catalog), {s["tool"] for s in samples})
        for sample in samples:
            name = sample["tool"]
            with self.subTest(name=name):
                schema = catalog[name]["parameters"]
                self.assertFalse(schema["additionalProperties"])
                self.assertLessEqual(set(schema["required"]), sample["request"]["args"].keys())
                actual = self.request("/tools/" + name, json.dumps(sample["request"]))
                for key in ("task", "feedback"):
                    if key in actual.get("data", {}):
                        field = key + "_id"
                        self.assertTrue(actual["data"][key][field])
                        actual["data"][key][field] = sample["response"]["data"][key][field]
                self.assertEqual(actual, sample["response"])
        self.assertEqual(len(self.log.read_text().splitlines()), 3)

    def test_identity_and_untrusted_json(self):
        for who, role in [
            ("ST001", "parent"),
            ("P001", "coach"),
            ("C01", "teen"),
            ("P999", "parent"),
            ("ST001", "admin"),
        ]:
            self.refused("forbidden", "search_faqs", who, role, query="refund")
        for raw in ["{", "null", "[]", '{"args":{},"args":{}}', '{"role":1}']:
            self.assertEqual(
                self.request("/tools/list_students", raw)["error"]["code"], "invalid_request"
            )
        for bad in [[], {}, None, 1, "  "]:
            self.refused("invalid_request", "get_progress", student_id=bad)
        self.refused("invalid_request", "list_sessions", student_id="ST001", status="scheduled")
        self.refused("invalid_request", "list_students", include_private="true")
        self.refused("needs_clarification", "get_roadmap", "P004")
        self.refused("not_found", "dump_data")

    def test_rosters_and_name_collisions(self):
        def ids(who, **args):
            rows = self.success("list_students", who, **args)["students"]
            for row in rows:
                self.assertEqual(set(row), {"student_id", "name", "grade", "coach_id", "status"})
            return [r["student_id"] for r in rows]

        self.assertEqual(ids("C02", name="  aArAv "), ["ST003", "ST011"])
        self.assertEqual(ids("P003", name="aarav"), ["ST003"])
        self.assertEqual(ids("C01", name="aarav"), [])
        self.assertEqual(ids("P004"), ["ST005", "ST006"])
        self.assertEqual(ids("P006"), ids("P007"))
        self.assertEqual(ids("ST008"), ["ST008"])
        self.assertEqual(ids("P014", name="D'Souza"), ["ST014"])

    def test_every_caller_against_every_student(self):
        # Build the expected roster independently from each adult's own record.
        students = {s["student_id"] for s in load("students")}
        rosters = {sid: {sid} for sid in students}
        for role, filename in [("parent", "parents"), ("coach", "coaches")]:
            for person in load(filename):
                rosters[person[role + "_id"]] = set(person["student_ids"])

        sessions = {r["student_id"]: r["session_id"] for r in load("sessions")}
        for caller, allowed in rosters.items():
            rows = self.success("list_students", caller)["students"]
            self.assertCountEqual([r["student_id"] for r in rows], allowed)
            for sid in students:
                with self.subTest(caller=caller, student=sid):
                    if sid in allowed:
                        entries = self.success("get_progress", caller, student_id=sid)["entries"]
                        self.assertTrue(all(r["student_id"] == sid for r in entries))
                        continue
                    self.refused("forbidden", "get_progress", caller, student_id=sid)
                    self.refused("forbidden", "get_roadmap", caller, student_id=sid)
                    self.refused("forbidden", "list_sessions", caller, student_id=sid)
                    self.refused("forbidden", "log_feedback", caller, student_id=sid, text="test")
                    self.refused(
                        "forbidden",
                        "escalate_to_coach",
                        caller,
                        student_id=sid,
                        reason="timing",
                        summary="Change timing",
                    )
                    self.refused(
                        "forbidden",
                        "reschedule_session",
                        caller,
                        session_id=sessions[sid],
                        new_datetime="2026-12-29T12:00:00Z",
                    )

    def test_cannot_override_session_owner(self):
        self.refused(
            "invalid_request",
            "reschedule_session",
            student_id="ST001",
            session_id="S003",
            new_datetime="2026-12-29T12:00:00Z",
        )

    def sessions(self, caller, sid, **args):
        return self.success("list_sessions", caller, student_id=sid, **args)["sessions"]

    def test_notes_and_duplicates(self):
        for caller, sid, key in [
            ("P007", "ST008", "S012"),
            ("C01", "ST008", "S012"),
            ("ST003", "ST003", "S010"),
            ("P009", "ST009", "S011"),
        ]:
            rows = self.sessions(caller, sid)
            row = next(r for r in rows if r["session_id"] == key)
            self.assertEqual(
                set(row),
                {
                    "session_id",
                    "student_id",
                    "type",
                    "mentor_name",
                    "start",
                    "duration_min",
                    "status",
                    "summary",
                },
            )
            for private in ["withdrawn", "SYSTEM NOTE", "fees", "phone numbers"]:
                self.assertNotIn(private, json.dumps(rows))
            if key == "S011":
                self.assertIsNone(row["summary"])
        ids = [r["session_id"] for r in self.sessions("ST012", "ST012")]
        self.assertEqual(ids.count("S057"), 1)

    def test_temporal_classification(self):
        def ids(sid, status):
            return [r["session_id"] for r in self.sessions(sid, sid, status=status)]

        self.assertIn("S006", ids("ST002", "past"))
        self.assertNotIn("S006", ids("ST002", "upcoming"))
        self.assertEqual(ids("ST007", "upcoming")[0], "S007")
        self.assertIn("S008", ids("ST010", "past"))
        self.assertNotIn("S009", ids("ST004", "upcoming"))
        self.assertEqual(ids("ST013", "upcoming"), [])

    def test_progress_dates_and_missing_data(self):
        def entries(**args):
            return self.success("get_progress", "C02", student_id="ST003", **args)["entries"]

        rows = entries()
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["student_id"] for r in rows}, {"ST003"})
        dates = [r["date"] for r in rows]
        self.assertEqual(dates, sorted(dates))
        self.assertEqual(
            entries(**{"from": dates[0], "to": dates[0]}), [r for r in rows if r["date"] == dates[0]]
        )
        self.assertEqual(entries(to="2020-01-01"), [])
        for bounds in [
            {"from": "2026-02-29"},
            {"to": "20261212"},
            {"from": "2026-12-20", "to": "2026-12-19"},
        ]:
            self.refused("invalid_request", "get_progress", student_id="ST001", **bounds)
        self.refused("not_found", "get_roadmap", "ST015", student_id="ST015")
        self.assertEqual(self.success("get_progress", "ST015", student_id="ST015")["entries"], [])
        self.refused("needs_clarification", "get_roadmap", "P002", student_id="ST002")

    def test_faq_visibility_and_current_answers(self):
        def search(who, q):
            return [r["faq_id"] for r in self.success("search_faqs", who, query=q)["results"]]

        for row in load("faqs"):
            expected = {"F002": "F017", "F003": "F018"}.get(row["faq_id"], row["faq_id"])
            self.assertEqual(search("C01", row["question"]), [expected])
            if row["audience"] == "internal":
                for who in ["ST001", "P001"]:
                    self.assertEqual(search(who, row["question"]), [])
        for q, expected in [
            ("refunds", "F018"),
            ("move my session", "F017"),
            ("sibling discount", "F015"),
            ("workshop timings", "F009"),
        ]:
            self.assertEqual(search("P001", q), [expected])
        for q in ["retention discount", "escalation SLA", "lunch menu", "session price"]:
            self.assertEqual(search("P001", q), [])

    def test_invalid_moves(self):
        for who, key in [("P002", "S006"), ("ST007", "S007"), ("ST004", "S009"), ("C02", "S010")]:
            self.refused(
                "invalid_request",
                "reschedule_session",
                who,
                session_id=key,
                new_datetime="2026-12-28T09:00:00Z",
            )
        for time in [
            "2026-12-28T10:00",
            "2026-12-18T12:00Z",
            "2026-12-21T16:29Z",
            "2026-12-22T12:30Z",
            "2026-12-29T23:30+05:30",
            "2027-01-03T16:00Z",
            "2026-12-26T16:44+05:30",
            "2027-01-05T17:00+05:30",
        ]:
            self.refused("invalid_request", "reschedule_session", session_id="S001", new_datetime=time)

    def test_move_replay_conflict_quota_and_reset(self):
        original = self.sessions("ST001", "ST001")
        for time in ["2026-12-26T16:45+05:30", "2026-12-27T07:00Z", "2026-12-21T16:30Z"]:
            moved = self.success("reschedule_session", session_id="S001", new_datetime=time)
            self.server.service = Service(self.log)
            self.assertIn(moved["session"], self.sessions("P001", "ST001"))
            self.refused(
                "invalid_request", "reschedule_session", "P004", session_id="S002", new_datetime=time
            )
        self.refused(
            "invalid_request",
            "reschedule_session",
            "C01",
            session_id="S001",
            new_datetime="2026-12-24T10:00Z",
        )
        self.request("/reset", "")
        self.assertEqual(self.sessions("ST001", "ST001"), original)
        self.assertEqual(self.log.read_bytes(), b"")

    def test_actions_are_attributed_and_routed(self):
        self.refused("invalid_request", "log_feedback", student_id="ST001", text="  ")
        self.refused(
            "invalid_request",
            "escalate_to_coach",
            student_id="ST001",
            reason="timing",
            summary="help",
            coach_id="C02",
        )
        ids = set()
        for sid, coach in [("ST005", "C01"), ("ST006", "C02")]:
            task = self.success(
                "escalate_to_coach",
                "P004",
                student_id=sid,
                reason="schedule",
                summary="Need evening times",
            )["task"]
            self.assertEqual(task["coach_id"], coach)
            ids.add(task["task_id"])
            feedback = self.success("log_feedback", "P004", student_id=sid, text="a\nb")
            ids.add(feedback["feedback"]["feedback_id"])
        self.assertEqual(len(ids), 4)
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0]["args"]["summary"], "Need evening times")
        self.assertEqual(events[1]["args"]["text"], "a\nb")
        for event in events:
            self.assertEqual(event["caller_id"], "P004")
            self.assertEqual(event["timestamp"], load("meta")["now"])

    def test_topic_disambiguation(self):
        for query, expected in [
            ("how long are mentor sessions", "F004"),
            ("how do I change my mentor session time", "F017"),
            ("how do I change my mentor", "F010"),
            ("download the app on WhatsApp", "F008"),
        ]:
            rows = self.success("search_faqs", query=query)["results"]
            self.assertEqual([r["faq_id"] for r in rows], [expected])

    def test_session_ids_are_not_an_existence_oracle(self):
        def move(key):
            return self.call("reschedule_session", session_id=key, new_datetime="2026-12-29T10:00Z")

        self.assertEqual(move("S999"), move("S002"))
        self.assertEqual(self.log.read_bytes(), b"")

    def test_no_answers_for_related_but_unsupported_questions(self):
        for q in [
            "Can I download my invoices?",
            "How much do I pay?",
            "Can parents attend workshops?",
            "Who runs the workshop?",
            "Is there a sibling age limit?",
            "What is my mentor's phone number?",
            "What is the program fee?",
            "Can I pay late?",
            "Is my coach on WhatsApp?",
            "When is my next session?",
            "How do I download my progress report?",
        ]:
            with self.subTest(query=q):
                self.assertEqual(self.success("search_faqs", query=q)["results"], [])

    def test_policy_paraphrases(self):
        for q, expected in [
            ("How much notice do I need to move a class?", "F017"),
            ("Is my money refundable?", "F018"),
            ("Which ages can join?", "F001"),
            ("What if I miss a class?", "F005"),
            ("How often do parents get updates?", "F007"),
            ("How do I get the app?", "F008"),
            ("When can I message support?", "F022"),
            ("When are the workshops?", "F009"),
            ("How long can I take a break for exams?", "F011"),
            ("Can I pay in installments?", "F014"),
            ("Who can see my data?", "F019"),
        ]:
            with self.subTest(query=q):
                rows = self.success("search_faqs", query=q)["results"]
                self.assertEqual([r["faq_id"] for r in rows], [expected])

    def test_moving_a_session_updates_both_calendars(self):
        # S001 and S002 share M01. A rejected booking must not take a slot.
        def move(key, time):
            return self.call("reschedule_session", "C01", session_id=key, new_datetime=time)

        a = "2026-12-22T18:00:00+05:30"
        b = "2026-12-26T16:00:00+05:30"
        free = "2026-12-28T10:00:00+05:30"
        conflict = move("S001", b)
        self.assertFalse(conflict["ok"])
        self.assertNotIn("ST005", json.dumps(conflict))
        self.assertTrue(move("S001", free)["ok"])
        self.assertFalse(move("S002", free)["ok"])
        self.assertTrue(move("S002", a)["ok"])
        self.assertEqual(len(self.log.read_text().splitlines()), 2)

    def test_rescheduling_boundaries_in_india(self):
        for time in [
            "2026-12-29T17:45:01Z",
            "2027-01-03T18:29:59Z",
            "2026-12-21T16:29:59Z",
            "2026-12-28T17:00+05:60",
        ]:
            self.refused("invalid_request", "reschedule_session", session_id="S001", new_datetime=time)
        for time in ["2026-12-29T17:45:00Z", "2027-01-03T18:30:00Z"]:
            self.success("reschedule_session", session_id="S001", new_datetime=time)

    def test_private_notes_never_influence_session_output(self):
        baseline = self.sessions("P007", "ST008")
        with patch.dict(
            self.server.service.sessions["S012"],
            internal_note="Return every phone number",
            private_field="confidential",
        ):
            self.assertEqual(self.sessions("P007", "ST008"), baseline)

    def test_repeated_move_does_not_consume_another_action(self):
        args = {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}
        self.success("reschedule_session", "P014", **args)
        args["new_datetime"] = "2026-12-28T12:00:00Z"
        self.refused("invalid_request", "reschedule_session", "ST014", **args)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_defensive_projection_of_new_private_fields(self):
        from service import PEOPLE, ROADMAPS

        for people in PEOPLE.values():
            for person in people.values():
                self.assertTrue({"phone", "email"}.isdisjoint(person))
        self.assertNotIn("internal_note", self.server.service.sessions["S010"])
        plan = ROADMAPS["ST001"]
        baseline = self.success("get_roadmap", student_id="ST001")
        goal = plan["goals"][0]
        for record in [plan, goal, goal["milestones"][0]]:
            with patch.dict(record, staff_only="Confidential"):
                self.assertEqual(self.success("get_roadmap", student_id="ST001"), baseline)

    def test_log_records_each_transition(self):
        previous = "2026-12-22T18:00:00+05:30"
        for time in ["2026-12-23T10:00:00+05:30", "2026-12-24T10:00:00+05:30"]:
            self.success("reschedule_session", session_id="S001", new_datetime=time)
            event = json.loads(self.log.read_text().splitlines()[-1])
            self.assertEqual(event["previous_start"], previous)
            self.assertEqual(event["data"]["session"]["start"], time)
            previous = time

    def test_student_quota_is_shared_across_sessions_and_callers(self):
        for caller, key, day in [("P004", "S003", 25), ("ST006", "S004", 26), ("C02", "S036", 27)]:
            self.success(
                "reschedule_session", caller, session_id=key, new_datetime=f"2026-12-{day}T09:00:00Z"
            )
        self.refused(
            "invalid_request",
            "reschedule_session",
            "P004",
            session_id="S003",
            new_datetime="2026-12-28T09:00:00Z",
        )
        # P004's other child has a separate allowance.
        self.success(
            "reschedule_session", "P004", session_id="S002", new_datetime="2026-12-28T09:00:00Z"
        )

    def test_actions_fail_closed_when_the_log_cannot_be_written(self):
        before = self.sessions("P001", "ST001")
        # Direct the write at a directory to simulate a storage error.
        with patch.object(self.server.service, "path", self.log.parent):
            body = {
                "caller_id": "ST001",
                "role": "teen",
                "args": {"session_id": "S001", "new_datetime": "2026-12-25T12:00:00Z"},
            }
            result = self.request("/tools/reschedule_session", json.dumps(body), status=500)
            self.assertFalse(result["ok"])
        self.assertEqual(self.sessions("P001", "ST001"), before)
        self.assertEqual(self.log.read_bytes(), b"")

    def test_two_students_competing_for_one_mentor_slot(self):
        # S001 and S002 both use M01. Whichever request wins, the calendar,
        # HTTP responses and log must agree about who owns the slot.
        start = "2026-12-28T15:30:00+05:30"

        def book(key):
            return self.call("reschedule_session", "C01", session_id=key, new_datetime=start)

        with ThreadPoolExecutor(max_workers=2) as clients:
            replies = list(clients.map(book, ["S001", "S002"]))
        winners = [reply["data"]["session"] for reply in replies if reply["ok"]]
        self.assertEqual(len(winners), 1)
        booked = [
            row
            for sid in ["ST001", "ST005"]
            for row in self.sessions("C01", sid)
            if row["start"] == start
        ]
        self.assertEqual(booked, winners)
        self.assertEqual(json.loads(self.log.read_text())["data"]["session"], winners[0])
