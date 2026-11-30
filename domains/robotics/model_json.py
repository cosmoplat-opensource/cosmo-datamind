"""Strict JSON transport for robot task extraction and staged ontology design."""
import json


def parse_model_json(raw):
    """Parse one complete JSON value, optionally enclosed in a Markdown JSON fence."""
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('duplicate JSON key')
            value[key] = item
        return value

    def invalid_constant(value):
        raise ValueError('nonfinite JSON value')
    if not isinstance(raw, str) or len(raw) > 2_000_000:
        raise ValueError('oversize or invalid response')
    raw = raw.strip()
    if raw.startswith('```'):
        opening, _, body = raw.partition('\n')
        payload, newline, closing = body.rpartition('\n')
        if opening.rstrip().lower() not in ('```json', '```') or not newline or closing != '```':
            raise ValueError('invalid JSON fence')
        raw = payload
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
