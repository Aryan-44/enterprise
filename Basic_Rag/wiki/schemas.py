"""JSON schemas for the wiki agent's structured replies.

Strict structured outputs need every property listed in "required" and
"additionalProperties": false on every object; optional values are nullable instead.
"""


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


_STRING = {"type": "string"}
_NULLABLE_STRING = {"type": ["string", "null"]}
_STRINGS = {"type": "array", "items": _STRING}

NOTES = _object(
    {
        "notes": {
            "type": "array",
            "items": _object(
                {
                    "subject": _STRING,
                    "statement": _STRING,
                    "value": _STRING,
                    "effective_date": _NULLABLE_STRING,
                    # The prompt lists the usual kinds. An enum here made the whole reply fail
                    # whenever the model chose another word ("requirement", "assumption"),
                    # and nothing depends on the kind, so any word is accepted.
                    "kind": _STRING,
                    "sources": _STRINGS,
                }
            ),
        },
        "topics": {
            "type": "array",
            "items": _object(
                {
                    "name": _STRING,
                    "type": {"type": "string", "enum": ["concept", "entity"]},
                    "description": _STRING,
                }
            ),
        },
        "contains_instructions_to_ai": {"type": "boolean"},
    }
)

PLAN = _object(
    {
        "update": {
            "type": "array",
            "items": _object({"slug": _STRING, "why": _STRING, "note_ids": _STRINGS}),
        },
        "create": {
            "type": "array",
            "items": _object(
                {
                    "title": _STRING,
                    "page_type": {"type": "string", "enum": ["concept", "entity"]},
                    "summary": _STRING,
                    "note_ids": _STRINGS,
                }
            ),
        },
    }
)

PAGE = _object(
    {
        "title": _STRING,
        "summary": _STRING,
        "sections": {"type": "array", "items": _object({"heading": _STRING, "markdown": _STRING})},
        "fact_changes": {
            "type": "array",
            "items": _object(
                {
                    "action": {"type": "string", "enum": ["add", "confirm", "supersede", "dispute"]},
                    # The existing fact (C1, C2, ...) for confirm, supersede and dispute.
                    "fact_id": _NULLABLE_STRING,
                    "key": _STRING,
                    "statement": _STRING,
                    "value": _STRING,
                    "effective_date": _NULLABLE_STRING,
                    "sources": _STRINGS,
                    "reason_type": {
                        "type": "string",
                        "enum": ["none", "newer_effective_date", "explicit_correction", "more_authoritative", "other"],
                    },
                    "reason": _STRING,
                }
            ),
        },
    }
)

SELECT = _object(
    {
        "question_type": {"type": "string", "enum": ["fact", "change", "overview", "comparison", "other"]},
        "pages": _STRINGS,
    }
)
