"""One definition for model discovery and request validation."""


class Refusal(Exception):
    def __init__(self, message, code="invalid_request"):
        self.error = {"code": code, "message": message}
        super().__init__(message)


def field(description, **constraints):
    return dict(type="string", description=description, pattern=r"\S", **constraints)


student = field("Exact student_id from list_students. Never infer it from a name.")
day = field("Inclusive local calendar date, YYYY-MM-DD.", format="date")
tools = {}


def register(name, description, /, required=(), **properties):
    tools[name] = {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


register(
    "list_students",
    "Start here to resolve a student in the caller's roster. Ask which one if several "
    "match. On forbidden, stop. Never probe other IDs.",
    name=field("Optional partial name, case and surrounding spaces ignored."),
)
register(
    "get_roadmap",
    "Read goals, milestones and due dates. On not_found say no plan is on file. On "
    "needs_clarification ask the coach to verify conflicting records.",
    ["student_id"],
    student_id=student,
)
register(
    "list_sessions",
    "Use upcoming for the next session. Times include UTC offsets. Omit status for full "
    "history including cancellations. Past sessions may still be marked scheduled.",
    ["student_id"],
    student_id=student,
    status=field("Future scheduled slots or history by start time.", enum=["upcoming", "past"]),
)
register(
    "get_progress",
    "Read dated progress notes oldest first. Omit either date for an open bound. Empty "
    "means no entries.",
    ["student_id"],
    student_id=student,
    **{"from": day, "to": day},
)
register(
    "search_faqs",
    "Look up one program policy. Use only what the returned answer explicitly covers. An "
    "empty result means unknown.",
    ["query"],
    query=field("One program question, e.g. how much notice to reschedule?"),
)
register(
    "reschedule_session",
    "Move a confirmed upcoming session from list_sessions. Ask for a time zone if missing. "
    "Both slots need 12h notice. Limit three moves per student per month. On "
    "invalid_request explain the restriction before asking for a different slot.",
    ["session_id", "new_datetime"],
    session_id=field("Exact session_id from list_sessions."),
    new_datetime=field(
        "Confirmed ISO timestamp including offset, e.g. 2026-12-28T17:30:00+05:30.", format="date-time"
    ),
)
register(
    "escalate_to_coach",
    "Create a task for the assigned coach when human help is requested, e.g. a mentor "
    "change. Do not claim the change is complete or promise a reply.",
    ["student_id", "reason", "summary"],
    student_id=student,
    reason=field("Short topic such as mentor_change."),
    summary=field("Specific request and relevant context for this student only."),
)
register(
    "log_feedback",
    "Record feedback once. This sends no message. Use escalate_to_coach separately if "
    "follow-up is requested.",
    ["student_id", "text"],
    student_id=student,
    text=field("The caller's actual feedback. Do not invent details."),
)


def validate(name, args):
    if name not in tools:
        raise Refusal("Unknown tool.", "not_found")
    schema = tools[name]["parameters"]
    fields = schema["properties"]
    if not isinstance(args, dict) or args.keys() - fields.keys():
        raise Refusal("Supply an args object containing only documented fields.")
    for key, value in args.items():
        if not isinstance(value, str) or not value.strip():
            raise Refusal(f"Supply a nonblank string for {key}.")
        if "enum" in fields[key] and value not in fields[key]["enum"]:
            raise Refusal(f"Choose {key} from {fields[key]['enum']}.")
    for key in schema["required"]:
        if key not in args:
            if key in ("student_id", "session_id"):
                raise Refusal(f"Ask which {key} to use.", "needs_clarification")
            raise Refusal(f"Missing {key}.")
