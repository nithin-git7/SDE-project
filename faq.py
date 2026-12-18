"""Use the same vocabulary for FAQ questions and incoming queries."""

import re


def normalize(text):
    return " ".join(re.findall("[a-z0-9]+", text.lower()))


def topic(q):
    """Recognize one supported intent. A shared noun alone is often misleading."""
    words = set(q.split())

    def has(terms):
        return not words.isdisjoint(terms.split())

    if has("refund refunds refundable refunded") or "money back" in q:
        return "refund"
    if has("escalate escalations escalation sla"):
        return "escalation"
    if has("retention renewal") or (has("discount discounts") and has("coach coaches")):
        return "retention"
    if has("discount discounts") or "second child" in q:
        return "sibling discount" if has("sibling siblings family second") else None
    if has("download install link") or "get the app" in q:
        return "app" if has("app") or "download link" in q else None
    if (has("whatsapp support") and has("hours timing timings when open available")) or q in {
        "whatsapp",
        "whatsapp support",
        "support on whatsapp",
    }:
        return "support hours"
    if has("workshop workshops"):
        if (
            has("when timing timings time held day days schedule dates frequency often")
            or len(words) == 1
        ):
            return "workshop schedule"
        return None
    if has("winter christmas holiday holidays"):
        return "winter break"
    if has("pause paused pausing freeze") or "on hold" in q or "take a break" in q:
        return "pause"

    session = has("session sessions class classes appointment appointments")
    if has("reschedule rescheduled rescheduling reschedules") or "re schedule" in q:
        return "rescheduling"
    if (session and has("miss missed misses missing skip skipped absent")) or "no show" in q:
        return "absence"
    if (
        (session and has("move moving shift shifting postpone change notice"))
        or "hours notice" in q
        or "how much notice" in q
    ):
        return "rescheduling"
    if (session or "check in" in q) and has("long duration length minutes"):
        return "duration"
    if has("mentor mentors") and has("change switch replace different new replacement"):
        return "mentor change"
    if has("coach coaches") and has("reach message contact talk speak reply respond response"):
        return "contact"

    if has("report reports") or (has("parent parents") and has("updates progress")):
        return "reports"
    if has("progress") and (has("track tracked tracking recorded logged") or q == "progress"):
        return "tracking"
    if has("roadmap roadmaps milestone milestones") or "road map" in q:
        return "roadmap"
    if has("privacy") or (
        has("data") and has("protected protection visible secure see access view protect")
    ):
        return "privacy"
    if has("upi instalments installments cards card") or "net banking" in q:
        return "payments"
    if has("payment payments pay") and (
        has("methods options accepted ways") or q.startswith(("how do", "how can")) or len(words) == 1
    ):
        return "payments"
    if has("certificate certificates certification portfolio"):
        return "certificate"
    if has("college university universities admissions") and (
        has("apply applications application admissions help") or len(words) == 1
    ):
        return "applications"
    if re.fullmatch(
        r"(?:what is (?:the )?)?(?:alcovia(?: program(?:me)?)?|program(?:me)?)(?: about)?", q
    ):
        return "overview"
    if has("program programme") and has("long duration length"):
        return "overview"
    if q == "overview" or (has("age ages") and has("eligible eligibility join allowed range")):
        return "overview"
    return None


def search(rows, role, query):
    # Filter before matching. A restricted policy must never fall back to a
    # loosely related public one. Collapse revisions by question, not FAQ ID.
    latest = {}
    for row in sorted(rows, key=lambda r: r["updated_at"]):
        if row["audience"] == "all" or (role == "coach" and row["audience"] == "internal"):
            latest[normalize(row["question"])] = row
    q = normalize(query)
    intent = topic(q)
    if q in latest:
        matches = [latest[q]]
    elif intent:
        matches = [row for question, row in latest.items() if topic(question) == intent]
    else:
        matches = []
    return [{key: row[key] for key in ("faq_id", "question", "answer", "updated_at")} for row in matches]
