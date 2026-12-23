"""Pieces the adapters share."""


class NeedsCheck(Exception):
    """The adapter fetched a response whose format has not been verified yet; nothing is parsed."""


def rows_of(value):
    """A list of dicts from an API field that may hold a list, a single dict, or nothing."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    return []


def text_of(row, *names):
    """The first non-empty string among `row[name]`, stripped."""
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ''


def joined(owner, runner):
    """`owner`, or `owner · runner` when a different body runs the program."""
    if not runner or runner == owner:
        return owner or None
    return f'{owner} · {runner}' if owner else runner
