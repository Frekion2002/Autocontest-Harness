"""One item shape for every source, plus the text helpers sources share: cleaning, application
periods, age ranges, regions, and the idempotent merge into `items.json`.

Unknown is `None` or `[]`, never "no limit": a condition the source did not state stays unknown.
"""
import hashlib
import html
import json
import re
from datetime import date, timedelta

FIELDS = ('id', 'source', 'title', 'org', 'category', 'summary', 'url', 'apply_url', 'opens_at',
          'deadline', 'deadline_text', 'conditions', 'raw_eligibility', 'updated_at', 'fetched_at')
# Bookkeeping kept next to the fields: which adapters list the item, when one last saw it, when a
# full listing stopped showing it, eligibility codes a source gives beyond `conditions`, and whether
# the latest successful fetch of an adapter that lists it still showed it. `recurs` says why a new
# application round is expected; `apply_closed` is a source's own "applications closed" mark.
EXTRA = ('listed_by', 'seen_at', 'closed_at', 'condition_codes', 'on_list', 'recurs', 'apply_closed')
ROUND_DAYS = 400  # a program whose last round ended longer ago than this is not expected to open again


def conditions(**known):
    """`regions` decide; `region_hints` are regions named only in free text (지원대상, hashtags) and
    never decide on their own."""
    base = {'age_min': None, 'age_max': None, 'regions': [], 'region_hints': [], 'student': None,
            'jobseeker': None, 'income_bands': [], 'startup_stage': []}
    for name, value in known.items():
        if name not in base:
            raise KeyError(name)
        base[name] = value
    return base


def item(source, native_id, fetched_at, **fields):
    """A new item `<source>-<native id>`; fields not given stay unknown."""
    record = {name: None for name in FIELDS}
    record.update(id=f'{source}-{native_id}', source=source, fetched_at=fetched_at)
    for name, value in fields.items():
        if name not in FIELDS and name not in EXTRA:
            raise KeyError(name)
        record[name] = value
    record['conditions'] = conditions(**(fields.get('conditions') or {}))
    return record


def clean(text):
    """Plain one-line text: entities unescaped (twice, for feeds that escape them twice), tags
    dropped, whitespace collapsed."""
    if text is None:
        return ''
    text = str(text)
    for _ in range(2):
        text = html.unescape(text)
    text = re.sub(r'<(?:br|/?p|/?div|/?li|/?tr|/?td|/?h\d)\b[^>]*>', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    return ' '.join(text.split())


def item_hash(record):
    """What a judgment depends on; `fetched_at` and bookkeeping are left out."""
    keys = ('title', 'org', 'summary', 'url', 'deadline', 'deadline_text', 'conditions', 'raw_eligibility',
            'condition_codes')
    body = json.dumps({key: record.get(key) for key in keys}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


# ---- dates

DATE = re.compile(r'(?<!\d)(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})(?!\d)'
                  r'|(?<!\d)(20\d{2})(\d{2})(\d{2})(?:\d{4}|\d{6})?(?!\d)')  # 20261231, 20261231093000
ROLLING = re.compile(r'(?<![가-힣])(?:상시|수시)|연중|예산\s*소진|소진\s*(?:시|될)')
# What may follow a date before a range mark: `일`, `.(월)`, a time.
DATE_TAIL = re.compile(r'^[.\s]*일?[.\s]*(?:\([월화수목금토일]\))?[.\s]*(?:\d{1,2}:\d{2})?\s*')


def dates_in(text):
    """`(date, start, end)` for every full calendar date in `text`."""
    found = []
    for match in DATE.finditer(text or ''):
        parts = match.groups()[:3] if match.group(1) else match.groups()[3:]
        try:
            found.append((date(*(int(part) for part in parts)), match.start(), match.end()))
        except ValueError:
            continue
    return found


def parse_period(text):
    """`(opens_at, deadline)` as ISO dates, each `None` unless the text makes it unambiguous.
    `A ~ B` with nothing else between gives both; two dates that are not one range (two rounds whose
    ends have no year) give nothing. A lone date followed by `~` is only the start; a lone date after
    `~`, before `까지`/`마감`, or with nothing in front of it is the deadline; anything else is unknown."""
    text = clean(text)
    found = dates_in(text)
    if len(found) == 2 and found[0][0] <= found[1][0]:
        if DATE_TAIL.sub('', text[found[0][2]:found[1][1]]).strip() in ('~', '∼'):
            return found[0][0].isoformat(), found[1][0].isoformat()
        return None, None
    if len(found) == 1:
        day, start, end = found[0]
        before, after = text[:start].strip(), DATE_TAIL.sub('', text[end:]).strip()
        if after.startswith(('~', '∼', '부터')):
            return day.isoformat(), None
        if before.endswith(('~', '∼')) or '까지' in after or '마감' in after or not before:
            return None, day.isoformat()
    return None, None


def iso_day(text):
    """The first full date in `text` as an ISO date, or None."""
    found = dates_in(clean(text))
    return found[0][0].isoformat() if found else None


def recent(day, today, days=ROUND_DAYS):
    """True when the ISO date `day` is no more than `days` before `today` (a date), or later."""
    return bool(day) and day >= (today - timedelta(days=days)).isoformat()


def is_rolling(text):
    """Open until filled or all year: 상시, 수시, 연중, 예산 소진 시까지."""
    return bool(ROLLING.search(text or ''))


# ---- ages

AGE_RANGE = re.compile(r'(\d{1,3})\s*세?\s*(?:이상)?\s*[~∼\-–]\s*(?:만\s*)?(\d{1,3})\s*세\s*(미만)?')
AGE_LOW = re.compile(r'(\d{1,3})\s*세\s*(이상|부터|초과)')
AGE_HIGH = re.compile(r'(\d{1,3})\s*세\s*(이하|까지|미만)')


def _segment_ages(text):
    match = AGE_RANGE.search(text)
    if match:
        high = int(match.group(2)) - (1 if match.group(3) else 0)
        return int(match.group(1)), high
    low, high = AGE_LOW.search(text), AGE_HIGH.search(text)
    if not low and not high:
        return None
    lo = (int(low.group(1)) + (1 if low.group(2) == '초과' else 0)) if low else None
    hi = (int(high.group(1)) - (1 if high.group(2) == '미만' else 0)) if high else None
    return lo, hi


def parse_ages(text):
    """`(age_min, age_max)` from text such as `만 19세 이상 ~ 만 34세 이하`. Comma-separated bands
    are alternatives, so their union is returned; an open side is `None`."""
    segments = [_segment_ages(part) for part in re.split(r'[,/]', clean(text))]
    segments = [segment for segment in segments if segment]
    if not segments:
        return None, None
    lows, highs = [lo for lo, _ in segments], [hi for _, hi in segments]
    return (None if None in lows else min(lows)), (None if None in highs else max(highs))


# ---- regions

SIDO = {
    '서울': ('서울특별시', '서울시'),
    '부산': ('부산광역시', '부산시'),
    '대구': ('대구광역시', '대구시'),
    '인천': ('인천광역시', '인천시'),
    '광주': ('광주광역시',),  # not 광주시, a city in 경기
    '대전': ('대전광역시', '대전시'),
    '울산': ('울산광역시', '울산시'),
    '세종': ('세종특별자치시', '세종시'),
    '경기': ('경기도',),
    '강원': ('강원특별자치도', '강원도'),
    '충북': ('충청북도',),
    '충남': ('충청남도',),
    '전북': ('전북특별자치도', '전라북도'),
    '전남': ('전라남도',),
    '경북': ('경상북도',),
    '경남': ('경상남도',),
    '제주': ('제주특별자치도', '제주도'),
}
MERGED = {'전남광주통합특별시': ('전남', '광주')}
FULL = sorted([(name, (short,)) for short, names in SIDO.items() for name in names]
              + list(MERGED.items()), key=lambda pair: -len(pair[0]))
SHORT = {short: (short,) for short in SIDO}
# Words that end like a city or county name but are not one.
NOT_SIGUNGU = {'광역시', '특별시', '자치시', '대도시', '신도시', '소도시', '예비군'}
SIGUNGU = re.compile(r'\s*[\])]?\s*([가-힣]{2,4}[시군])(?![가-힣])')


def _sigungu(text, end, shorts):
    match = SIGUNGU.match(text, end)
    if not match or match.group(1) in NOT_SIGUNGU:
        return None
    name = match.group(1)
    if any(name in SIDO[short] for short in shorts):
        return None
    return name


def _add(found, shorts, sigungu=None):
    for short in shorts:
        found.append(f'{short} {sigungu}' if sigungu and len(shorts) == 1 else short)


def regions_in(text):
    """Regions a title or text names: full province names anywhere (`경기도`, `대구광역시`) and
    short names in square brackets (`[경기]`, the boards' region tag), each with the city or county
    right after it when present (`대구 달성군`). Bare short names in prose (`경기` also means
    economy) and in parentheses (`OO대학교(서울)` names a campus, not who may apply) are ignored."""
    text = clean(text)
    found, taken = [], []
    for name, shorts in FULL:
        for match in re.finditer(re.escape(name), text):
            if any(start <= match.start() < end for start, end in taken):
                continue
            taken.append((match.start(), match.end()))
            _add(found, shorts, _sigungu(text, match.end(), shorts))
    for match in re.finditer(r'\[(%s)\]' % '|'.join(SIDO), text):
        _add(found, SHORT[match.group(1)], _sigungu(text, match.end(), SHORT[match.group(1)]))
    return unique(found)


def regions_from_org(org):
    """Regions of a local-government organization name (`경기도`, `경기도 고양시`, `대구광역시`);
    an agency or ministry name gives none."""
    org = clean(org)
    for name, shorts in FULL:
        if org == name or org.startswith(name + ' '):
            found = []
            _add(found, shorts, _sigungu(org, len(name), shorts))
            return found
    return []


def listing_regions(title, owner):
    """Regions of a board listing: the title's, plus the owner organization's unless the owner
    only adds the bare province of a city the title already names (`[경기] 광명시 …` owned by
    `경기도 · 기초자치단체` is a 광명시 program, not a province-wide one)."""
    from_title = regions_in(title)
    extra = [region for region in regions_from_org(owner)
             if ' ' in region or not any(t.startswith(region + ' ') for t in from_title)]
    return unique(from_title + extra)


def regions_from_tokens(text):
    """Regions from a list field such as `전국` or `서울, 경기` (short or full names)."""
    found = []
    for token in re.split(r'[,/·\s]+', clean(text)):
        if token == '전국':
            found.append('전국')
        elif token in SIDO:
            found.append(token)
        else:
            for name, shorts in FULL:
                if token == name:
                    found.extend(shorts)
    return unique(found)


def unique(values):
    seen, out = set(), []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


# ---- store

def merge(store, fresh, adapter, now):
    """Merge `fresh` items into `store` (id -> item) in place and return the ids that were new.
    A known field is never replaced by an unknown one, so merging the same items twice changes
    nothing but `fetched_at` and `seen_at`."""
    new = []
    for record in fresh:
        old = store.get(record['id'])
        if old is None:
            store[record['id']] = old = record
            new.append(record['id'])
        else:
            for name, value in record.items():
                if name == 'conditions':
                    for key, known in (value or {}).items():
                        if known not in (None, [], ''):
                            old.setdefault('conditions', conditions())[key] = known
                elif value not in (None, [], ''):
                    old[name] = value
        old['listed_by'] = sorted(set(old.get('listed_by') or []) | {adapter})
        old['seen_at'] = now
        old.pop('closed_at', None)
    return new


def on_list(record, sources):
    """True when the latest successful fetch of an adapter that lists `record` showed it (`sources`
    is `state['sources']`; `merge` stamps `seen_at` with the same time as `last_success`)."""
    return bool(record.get('seen_at')) and any(
        record['seen_at'] == (sources.get(name) or {}).get('last_success') for name in record.get('listed_by') or [])


def close_missing(store, adapter, seen_ids, now):
    """After a complete listing by `adapter` (one that shows every open item), mark the items it
    listed before but no longer shows as closed."""
    closed = 0
    for record in store.values():
        if adapter in (record.get('listed_by') or []) and record['id'] not in seen_ids and not record.get('closed_at'):
            record['closed_at'] = now
            closed += 1
    return closed
