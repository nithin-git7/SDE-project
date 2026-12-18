import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import faq
from catalog import Refusal, validate

ROOT = Path(__file__).resolve().parent


def load(name):
    return json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf8"))


def pick(row, fields):
    return {key: row[key] for key in fields.split()}


def index(name, key, fields=None):
    records = {}
    for row in load(name):
        if fields:
            row = pick(row, fields)
        if records.setdefault(row[key], row) != row:
            raise ValueError(f"Conflicting {key} in {name}")
    return records


meta = load("meta")
ZONE = ZoneInfo(meta["timezone"])
NOW = datetime.fromisoformat(meta["now"]).astimezone(ZONE)
# F017 and F016 are the active policies in the supplied snapshot.
NOTICE = timedelta(hours=12)
MONTHLY_LIMIT = 3
BREAK_START = datetime(NOW.year, 12, 30, tzinfo=ZONE)
BREAK_END = datetime(NOW.year + 1, 1, 4, tzinfo=ZONE)

# Keep contacts and internal notes out of the working set entirely.
STUDENTS = index("students", "student_id", "student_id name grade parent_ids coach_id status")
PEOPLE = {
    "teen": STUDENTS,
    "parent": index("parents", "parent_id", "parent_id student_ids"),
    "coach": index("coaches", "coach_id", "coach_id student_ids"),
}
ROADMAPS = index("roadmaps", "student_id")
FAQS = load("faqs")
PROGRESS = sorted(load("progress_logs"), key=lambda r: r["date"])
for entry in PROGRESS:
    entry["student_id"] = entry["student_id"].upper()


def load_sessions():
    return index(
        "sessions",
        "session_id",
        "session_id student_id mentor_id mentor_name type start duration_min status summary_for_family",
    )


def roster(caller, role):
    if not isinstance(role, str) or not isinstance(caller, str):
        raise Refusal("Supply caller_id and role as strings.")
    person = PEOPLE.get(role, {}).get(caller)
    if not person:
        raise Refusal("Unverified caller or role. Stop here.", "forbidden")
    if role == "teen":
        return {caller: person}
    return {
        sid: s
        for sid, s in STUDENTS.items()
        if sid in person["student_ids"]
        and (caller in s["parent_ids"] if role == "parent" else caller == s["coach_id"])
    }


def list_students(allowed, name):
    query = " ".join(name.casefold().split())
    students = []
    for student in allowed.values():
        display = " ".join(student["name"].split())
        if query in display.casefold():
            students.append(dict(pick(student, "student_id grade coach_id status"), name=display))
    return {"students": students}


def authorize(allowed, sid):
    if sid not in allowed:
        raise Refusal("Use only IDs returned by list_students.", "forbidden")
    return allowed[sid]


def roadmap(sid):
    plan = ROADMAPS.get(sid)
    if not plan:
        raise Refusal("No roadmap on file.", "not_found")
    # A later explicit contradiction needs reconciliation, not a silent override.
    done = {
        m["title"].casefold() for g in plan["goals"] for m in g["milestones"] if m["status"] == "done"
    }
    for log in PROGRESS:
        if log["student_id"] == sid and log["date"] > plan["updated_at"]:
            text = log["text"].casefold()
            if any(f"'{title}' is still pending" in text for title in done):
                raise Refusal(
                    "A newer progress note disputes a completed milestone. Ask the coach to verify.",
                    "needs_clarification",
                )
    result = pick(plan, "student_id updated_at")
    result["goals"] = []
    for goal in plan["goals"]:
        public = pick(goal, "goal_id title")
        public["milestones"] = [
            pick(m, "milestone_id title status due_date") for m in goal["milestones"]
        ]
        result["goals"].append(public)
    return result


def progress(sid, args):
    try:
        for key in ("from", "to"):
            if key in args and date.fromisoformat(args[key]).isoformat() != args[key]:
                raise ValueError
    except ValueError:
        raise Refusal("Use valid YYYY-MM-DD calendar dates.") from None
    start, end = args.get("from", "0001-01-01"), args.get("to", "9999-12-31")
    if start > end:
        raise Refusal("from cannot follow to.")
    return {
        "entries": [
            pick(r, "log_id student_id date text")
            for r in PROGRESS
            if r["student_id"] == sid and start <= r["date"] <= end
        ]
    }


def timestamp(value):
    try:
        if not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?"
            r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
            value,
        ):
            raise ValueError
        return datetime.fromisoformat(value).astimezone(ZONE)
    except (ValueError, OverflowError):
        raise Refusal("Provide a valid ISO date and time with UTC offset.") from None


def public_session(row):
    result = pick(row, "session_id student_id type mentor_name start duration_min status")
    result["summary"] = row["summary_for_family"] or None
    return result


def end_time(row):
    try:
        return timestamp(row["start"]) + timedelta(minutes=row["duration_min"])
    except OverflowError:
        raise Refusal("Session ends outside the supported calendar.") from None


class Service:
    """One serial request loop. Replay committed actions after process restarts."""

    def __init__(self, path=ROOT / "actions_log.jsonl"):
        self.path = path
        self.sessions = load_sessions()
        self.moves = Counter()
        if path.exists():
            with path.open(encoding="utf8") as log:
                for line in log:
                    self.apply(json.loads(line))

    def reset(self):
        self.path.write_text("", encoding="utf8")
        self.sessions = load_sessions()
        self.moves.clear()

    def apply(self, event):
        if event["tool"] == "reschedule_session":
            session = event["data"]["session"]
            self.sessions[session["session_id"]]["start"] = session["start"]
            self.moves[session["student_id"], event["timestamp"][:7]] += 1

    def list_sessions(self, sid, status):
        rows = []
        for row in self.sessions.values():
            if row["student_id"] != sid:
                continue
            future = timestamp(row["start"]) > NOW
            if status == "upcoming" and (not future or row["status"] != "scheduled"):
                continue
            if status == "past" and future:
                continue
            rows.append(public_session(row))
        return {"sessions": sorted(rows, key=lambda r: timestamp(r["start"]))}

    def plan_move(self, allowed, args):
        row = self.sessions.get(args["session_id"])
        if not row or row["student_id"] not in allowed:
            raise Refusal("Use only IDs returned by list_sessions.", "forbidden")
        sid = row["student_id"]
        student = allowed[sid]
        old = timestamp(row["start"])
        if student["status"] != "active" or row["status"] != "scheduled" or old <= NOW:
            raise Refusal("Only future scheduled sessions for active students can move.")
        new = timestamp(args["new_datetime"])
        if new == old:
            raise Refusal("Session is already at this time.")
        if min(old, new) < NOW + NOTICE:
            raise Refusal("Allow at least 12 hours before both slots.")
        if self.moves[sid, NOW.strftime("%Y-%m")] >= MONTHLY_LIMIT:
            raise Refusal("Monthly reschedule limit reached.")
        candidate = dict(row, start=new.isoformat())
        end = end_time(candidate)
        # Half-open intervals allow back-to-back sessions.
        if new < BREAK_END and end > BREAK_START:
            raise Refusal("Choose a time outside the winter break.")
        for other in self.sessions.values():
            if other is row or other["status"] != "scheduled":
                continue
            shared = other["student_id"] == sid or other["mentor_id"] == row["mentor_id"]
            if shared and new < end_time(other) and timestamp(other["start"]) < end:
                raise Refusal("Slot unavailable. Ask for another time.")
        return {"session": public_session(candidate)}

    def call(self, name, body):
        if not isinstance(body, dict) or body.keys() != {"caller_id", "role", "args"}:
            raise Refusal("Supply exactly caller_id, role and args.")
        caller, role, args = body["caller_id"], body["role"], body["args"]
        allowed = roster(caller, role)
        validate(name, args)
        if name == "list_students":
            return list_students(allowed, args.get("name", ""))
        if name == "search_faqs":
            return {"results": faq.search(FAQS, role, args["query"])}
        if name == "reschedule_session":
            data = self.plan_move(allowed, args)
            return self.record(name, body, data)

        sid = args["student_id"]
        student = authorize(allowed, sid)
        if name == "get_roadmap":
            return roadmap(sid)
        if name == "get_progress":
            return progress(sid, args)
        if name == "list_sessions":
            return self.list_sessions(sid, args.get("status"))
        if name == "escalate_to_coach":
            data = {
                "task": {
                    "task_id": "T-" + uuid4().hex,
                    "student_id": sid,
                    "coach_id": student["coach_id"],
                    "reason": args["reason"],
                }
            }
        elif name == "log_feedback":
            data = {"feedback": {"feedback_id": "FB-" + uuid4().hex, "student_id": sid}}
        else:
            raise Refusal("Unknown action.", "not_found")

        return self.record(name, body, data)

    def record(self, name, body, data):
        # Persist first. Replay and live calls use exactly the same state change.
        event = dict(tool=name, timestamp=NOW.isoformat(), **body, data=data)
        if name == "reschedule_session":
            event["previous_start"] = self.sessions[body["args"]["session_id"]]["start"]
        with self.path.open("a", encoding="utf8") as log:
            log.write(json.dumps(event) + "\n")
        self.apply(event)
        return data
