"""Source adapters and the collect step.

An adapter is a module with:
  NAME      adapter name, its key in `state.json`
  SITE      id namespace: items are `<SITE>-<native id>`, so two adapters of one site (an RSS feed
            and an API) merge into the same item
  LABEL     Korean name for the report
  KEY       its name in `keys.json`, or None when no key is needed
  COMPLETE  True when one successful fetch lists every open item, so an item it no longer lists
            is closed
  fetch(ctx) -> list of items; raises FetchError or ValueError on failure, NeedsCheck when the
            response format is not verified yet

A source that fails keeps its previous items; an empty result counts as a failure.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ..common import FetchError, load_items, load_state, redact, save_items, save_state, stamp
from ..model import close_missing, merge
from .base import NeedsCheck  # noqa: F401  (re-exported for callers)
from . import bizinfo_api, bizinfo_list, gov24, kstartup_api, kstartup_rss, youthcenter

ADAPTERS = (kstartup_rss, bizinfo_list, kstartup_api, bizinfo_api, gov24, youthcenter)
KEEP_DAYS = 30  # closed or expired items are dropped from items.json after this many days


@dataclass
class Context:
    http: object
    key: str
    known: frozenset
    cursor: dict
    now: datetime
    base: Path
    secrets: tuple = field(default=())

    @property
    def now_iso(self):
        return stamp(self.now)


def prune(items, now):
    cutoff = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    dropped = [key for key, record in items.items()
               if (record.get('deadline') or '9999') < cutoff or (record.get('closed_at') or '9999')[:10] < cutoff]
    for key in dropped:
        del items[key]
    return len(dropped)


def collect(base, http, keys, now, adapters=ADAPTERS):
    """Run every adapter once, merge into `items.json` and record each outcome in `state.json`.
    Returns one summary dict per adapter (no URLs, no key values)."""
    items, state = load_items(base), load_state(base)
    summary = []
    for adapter in adapters:
        entry = state['sources'].setdefault(adapter.NAME, {})
        key = keys.get(adapter.KEY, '') if adapter.KEY else ''
        if adapter.KEY and not key:
            entry['status'] = 'no_key'
            summary.append({'source': adapter.NAME, 'status': 'no_key'})
            continue
        entry['last_attempt'] = stamp(now)
        secrets = (key,) if key else ()
        ctx = Context(http, key, frozenset(items), entry.setdefault('cursor', {}), now, Path(base), secrets)
        try:
            fresh = adapter.fetch(ctx)
            if not fresh:
                raise ValueError('no_items')
        except NeedsCheck as note:
            entry.update(status='needs_check', note=redact(note, secrets))
            summary.append({'source': adapter.NAME, 'status': 'needs_check'})
            continue
        except FetchError as error:
            code, detail = error.code, redact(error, secrets)
        except Exception as error:  # one broken adapter must not stop the others
            code, detail = type(error).__name__, redact(error, secrets)[:200]
        else:
            new = merge(items, fresh, adapter.NAME, stamp(now))
            closed = close_missing(items, adapter.NAME, {record['id'] for record in fresh}, stamp(now)) \
                if adapter.COMPLETE else 0
            entry.update(status='ok', last_success=stamp(now), count=len(fresh), new=len(new), closed=closed,
                         error=None)
            summary.append({'source': adapter.NAME, 'status': 'ok', 'count': len(fresh), 'new': len(new),
                            'closed': closed})
            continue
        entry.update(status='error', error={'at': stamp(now), 'code': code, 'detail': detail})
        summary.append({'source': adapter.NAME, 'status': 'error', 'code': code})
    pruned = prune(items, now)
    save_items(base, items)
    save_state(base, state)
    if pruned:
        summary.append({'pruned': pruned})
    return summary

