# Alcovia assistant tools

**Which Aarav?** Coach C02 works with two. Parent P003 can see only one. Each search starts with the caller’s roster, then matches names.

## Run and test

Run `python3 server.py` with Python 3.11+ and system time zone data. No packages required. Override port 8000 with `PORT`.

In another terminal, expect ST003 and ST011 for C02, then only ST003 for P003.

```sh
url=http://127.0.0.1:8000/tools/list_students
curl -s "$url" --json '{"caller_id":"C02","role":"coach","args":{"name":"Aarav"}}'
curl -s "$url" --json '{"caller_id":"P003","role":"parent","args":{"name":"Aarav"}}'
```

Run `python3 -m unittest -v`. The [HTTP tests](test_tools.py) use a temporary log and cover the [eight sample calls](data/sample_calls.json), all 495 caller–student pairs, and failed writes. Try the [double-booking test](test_tools.py#L468) to see two students compete for one mentor slot.

## Decisions from the [dataset](https://github.com/gaurav-alcovia/sde-intern-take-home/tree/ac5355261c2c056b1f7e2952f8df8a464fa22522/data)

| Finding | Behaviour |
| --- | --- |
| P004 has two children. ST008 has two parents. | Require explicit IDs and reciprocal links. Teens see themselves. All roles can act within their roster. Contacts and internal notes, including the instruction in S010, are discarded on load. |
| L057 contradicts ST002's roadmap. ST015 has no plan. | A newer note explicitly calling a completed milestone pending returns `needs_clarification`. A missing plan returns `not_found`. Empty histories return lists. Progress dates are inclusive and lowercase `st003` is normalized. |
| S057 repeats. S006 is past but marked scheduled. | Deduplicate by ID and compare instants against [meta.json](data/meta.json). Upcoming requires a future scheduled slot. Unfiltered results includes cancellations. |
| Refund and rescheduling policies changed. | Use the latest visible version per question. Internal FAQs are coach-only. English topic matching can miss paraphrases. Empty results mean unknown. |
| S068 falls in the winter break. | Preserve existing bookings. Block moves into Dec 30–Jan 3 IST. Require an active student, 12 hours before both slots, and no student or mentor overlap. Allow three moves per student per request month, starting at zero. |

## Local use

`GET /tools` lists schemas. `POST /tools/<name>` returns an `ok` flag and data or an error. One process serializes actions and replays `actions_log.jsonl` on restart. Moves record both times. No messages are sent. Keep the server private. It trusts app-supplied identity and `POST /reset` clears the log and restores the dataset without authentication.
