"""Shared plumbing for the benefits collector: data paths, API keys, polite HTTP and redaction.

Root discovery and atomic private files come from `controllers.common`, so `ACH_HOME` selects the
same checkout and `data/` for both packages.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from controllers.common import (Ach, AchError, DaemonLock, LockHeld, atomic_write,  # noqa: F401
                                atomic_write_json, parse_time, read_json, root)

KST = timezone(timedelta(hours=9))
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) contest-harness'
KEY_NAMES = ('data_go_kr', 'bizinfo', 'youthcenter')
MAX_BYTES = 20 * 1024 * 1024  # a larger answer is not a list page or an API page
# Query parameters that carry an API key. Their values never reach logs, errors or files.
KEY_PARAMS = ('serviceKey', 'crtfcKey', 'apiKeyNm')
_NAMES = '|'.join(KEY_PARAMS)
KEY_FORMS = (
    re.compile(r'(\b(?:%s)=)[^&#\s"\'<>]*' % _NAMES, re.IGNORECASE),  # serviceKey=...
    re.compile(r'((?:%s)%%3D)(?:(?!%%26)[^&#\s"\'<>])*' % _NAMES, re.IGNORECASE),  # serviceKey%3D... inside a URL
    re.compile(r'("(?:%s)"\s*:\s*")(?:[^"\\]|\\.)*' % _NAMES, re.IGNORECASE),  # "apiKeyNm":"..."
)


def data_dir():
    return root() / 'data' / 'benefits'


def now_kst():
    return datetime.now(KST)


def stamp(moment):
    return moment.astimezone(KST).isoformat(timespec='seconds')


def parse_time_kst(value):
    moment = parse_time(value)
    return moment.astimezone(KST) if moment else None


def redact(text, secrets=()):
    """`text` with key values replaced by `***` (`serviceKey=…`, a URL-encoded `serviceKey%3D…` and a
    JSON `"apiKeyNm":"…"`), and any known secret value (raw or percent-encoded) removed wherever it
    appears."""
    text = str(text)
    for form in KEY_FORMS:
        text = form.sub(r'\1***', text)
    for secret in secrets:
        if not secret:
            continue
        for form in {secret, urllib.parse.quote(secret, safe=''), urllib.parse.quote_plus(secret)}:
            text = text.replace(form, '***')
    return text


def place(url, secrets=()):
    """Host and path of `url` for messages: the query, where keys travel, is dropped."""
    parts = urllib.parse.urlsplit(url)
    return redact(parts.netloc + parts.path, secrets)


def service_key(key):
    """data.go.kr issues an encoded and a decoded form of one key; requests encode it once, so an
    encoded key pasted into keys.json is decoded first."""
    return urllib.parse.unquote(key) if '%' in key else key


def load_keys(base):
    """`(keys, warnings)` from `<base>/keys.json`. A missing file means no keys; a file that group
    or others can read is used but reported."""
    path = Path(base) / 'keys.json'
    keys = {name: '' for name in KEY_NAMES}
    warnings = []
    if not path.exists():
        return keys, warnings
    if os.stat(path).st_mode & 0o077:
        warnings.append('keys.json 권한이 600이 아니다(chmod 600 data/benefits/keys.json)')
    try:
        stored = json.loads(path.read_text(encoding='utf-8'))
    except ValueError:
        warnings.append('keys.json이 JSON이 아니어서 키를 읽지 못했다')
        return keys, warnings
    for name in KEY_NAMES:
        value = stored.get(name) if isinstance(stored, dict) else None
        if isinstance(value, str):
            keys[name] = value.strip()
    return keys, warnings


class FetchError(RuntimeError):
    """A failed request. The message names only the host and path, never the query."""

    def __init__(self, code, where, status=None):
        self.code, self.where, self.status = code, where, status
        super().__init__(f'{code} ({where})')


class Http:
    """GET with a timeout, at least `min_interval` seconds between requests to one host, and
    retries with backoff on network errors, 429 and 5xx. Other statuses fail at once."""

    def __init__(self, min_interval=1.0, timeout=30, backoff=(2, 6), opener=urllib.request.urlopen,
                 sleep=time.sleep, clock=time.monotonic):
        self.min_interval, self.timeout, self.backoff = min_interval, timeout, tuple(backoff)
        self.opener, self.sleep, self.clock = opener, sleep, clock
        self.last = {}

    def _wait(self, host):
        last = self.last.get(host)
        if last is not None:
            left = self.min_interval - (self.clock() - last)
            if left > 0:
                self.sleep(left)

    def get(self, url, params=None, secrets=()):
        """`(content_type, body bytes)` of a 2xx answer, or `FetchError`."""
        parts = urllib.parse.urlsplit(url)
        where = place(url, secrets)
        query = urllib.parse.urlencode(params or {})
        full = f'{url}?{query}' if query else url
        request = urllib.request.Request(full, headers={'User-Agent': UA, 'Accept-Language': 'ko-KR,ko;q=0.9'})
        for attempt in range(len(self.backoff) + 1):
            self._wait(parts.netloc)
            status, retry = None, True
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    body = response.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        raise FetchError('too_large', where)
                    return response.headers.get('Content-Type', ''), body
            except urllib.error.HTTPError as error:
                status = error.code
                retry = status == 429 or status >= 500
                code = f'http_{status}'
            except (urllib.error.URLError, OSError):
                code = 'network'
            finally:
                self.last[parts.netloc] = self.clock()
            if not retry or attempt == len(self.backoff):
                # `from None`: the original exception carries the full URL, key included.
                raise FetchError(code, where, status) from None
            self.sleep(self.backoff[attempt])
        raise AssertionError('unreachable')

    def get_text(self, url, params=None, secrets=()):
        content_type, body = self.get(url, params, secrets)
        match = re.search(r'charset=([\w-]+)', content_type or '', re.IGNORECASE)
        return body.decode(match.group(1) if match else 'utf-8', errors='replace')

    def get_json(self, url, params=None, secrets=()):
        """Parsed JSON. An HTML page (a login, error or maintenance page) or anything else that is
        not JSON is a `FetchError`."""
        text = self.get_text(url, params, secrets).strip()
        if text.startswith('<'):
            raise FetchError('html_instead_of_json', place(url, secrets))
        try:
            return json.loads(text)
        except ValueError:
            raise FetchError('invalid_json', place(url, secrets)) from None


# ---- private files under data/benefits/ (atomic, 0600)

def ensure_dir(base):
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    return base


def load_items(base):
    stored = read_json(Path(base) / 'items.json', {}) or {}
    return {record['id']: record for record in stored.get('items') or [] if isinstance(record, dict) and record.get('id')}


def save_items(base, items):
    atomic_write_json(ensure_dir(base) / 'items.json', {'version': 1, 'items': [items[key] for key in sorted(items)]})


def load_state(base):
    state = read_json(Path(base) / 'state.json', {}) or {}
    state.setdefault('version', 1)
    state.setdefault('sources', {})
    state.setdefault('shown', {})
    return state


def save_state(base, state):
    atomic_write_json(ensure_dir(base) / 'state.json', state)
