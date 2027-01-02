"""Reads the JSON object in the answer of a model."""

import json
import re
from typing import Optional

_THINKING = re.compile(r"<think>.*?</think>", re.DOTALL)


def parse_json_object(text: str) -> Optional[dict]:
    """The object, also inside a code block or after some words. None when it is damaged."""
    text = _THINKING.sub("", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
