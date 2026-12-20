import re

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
PATTERN = re.compile(r"(\d+)\s*([smhdw])", re.I)


def parse(text: str | None) -> int | None:
    """'1d', '10m', '1h30m' -> seconds. Galat format ho to None."""
    if not text:
        return None
    text = text.strip().lower()
    matches = PATTERN.findall(text)
    if not matches or PATTERN.sub("", text).strip():
        return None
    return sum(int(n) * UNITS[u] for n, u in matches)


def is_duration(text: str) -> bool:
    return parse(text) is not None
