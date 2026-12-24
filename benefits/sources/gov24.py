"""정부24 public services (혜택), data.go.kr open API 15113968 (key `data_go_kr`).

Every run reads the whole catalogue: `serviceList` and `supportConditions`, about 11,000 rows each,
in pages of 1,000 (22 requests). A list that ends before its stated total is a failure, so a cut
answer never closes services. A condition record merges into the service with the same 서비스ID.

The catalogue holds standing services, and most come back every year: one whose application period
has passed stays an item with `recurs` set, for the next round.

How the JA flag values are written is not verified either: `Y`/`N` style values are read, any
other form is left unknown and listed in the source state as `unknown_flag_values`.
"""
from ..common import service_key
from ..model import clean, iso_day, item, parse_period, regions_in, unique
from .base import rows_of, text_of

NAME = 'gov24'
SITE = 'gov24'
LABEL = '정부24 공공서비스(혜택)'
KEY = 'data_go_kr'
COMPLETE = True
BASE = 'https://api.odcloud.kr/api/gov24/v3'
PER_PAGE = 1000
MAX_PAGES = 100
RECURS = '정부24 목록에 남아 있는 제도'

INCOME = {'JA0201': '0-50', 'JA0202': '51-75', 'JA0203': '76-100', 'JA0204': '101-200', 'JA0205': '200+'}
STAGES = {'JA1101': '예비창업', 'JA1102': '창업(영업중)'}
# Occupation flags are alternatives: a student or jobseeker requirement is read only when it is
# the one occupation flag set.
OCCUPATION = ('JA0313', 'JA0314', 'JA0315', 'JA0316', 'JA0317', 'JA0318', 'JA0319', 'JA0320', 'JA0326', 'JA0327')
# Flags kept as labels for the reader (household and group conditions the rules do not decide).
LABELS = {
    'JA0101': '남성', 'JA0102': '여성', 'JA0301': '예비부모/난임', 'JA0302': '임산부', 'JA0303': '출산/입양',
    'JA0313': '농업인', 'JA0314': '어업인', 'JA0315': '축산업인', 'JA0316': '임업인', 'JA0317': '초등학생',
    'JA0318': '중학생', 'JA0319': '고등학생', 'JA0320': '대학생/대학원생', 'JA0326': '근로자/직장인',
    'JA0327': '구직자/실업자', 'JA0328': '장애인', 'JA0329': '국가보훈대상자', 'JA0330': '질병/질환자',
    'JA0401': '다문화가족', 'JA0402': '북한이탈주민', 'JA0403': '한부모가정/조손가정', 'JA0404': '1인가구',
    'JA0411': '다자녀가구', 'JA0412': '무주택세대', 'JA0413': '신규전입', 'JA0414': '확대가족',
    'JA1103': '생계곤란/폐업예정자', 'JA2101': '중소기업', 'JA2102': '사회복지시설', 'JA2103': '기관/단체',
}
YES, NO = {'Y', 'YES', 'TRUE', '1', 'O'}, {'N', 'NO', 'FALSE', '0', 'X', ''}
# Flag groups whose flags are alternatives (gender, kinds of person, kinds of household): a service
# open to everyone sets every flag of a group, and such a group restricts nothing.
GROUPS = ('JA01', 'JA03', 'JA04')


def restricting(flags):
    """Labels of the set flags, without the groups whose every flag is set."""
    out = []
    for code, label in sorted(LABELS.items()):
        if not flags.get(code):
            continue
        if code[:4] in GROUPS and all(flags.get(other) for other in LABELS if other[:4] == code[:4]):
            continue
        out.append(label)
    return out


def flag(value, unknown):
    """True, False, or None for a JA flag value; an unrecognised form is added to `unknown`."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().upper()
    if text in YES:
        return True
    if text in NO:
        return False
    unknown.add(text[:20])
    return None


def age(value):
    """An age bound, or None. 0 and 100 or more are placeholders for "no bound", not ages."""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 100 else None


def page_of(payload):
    """`(rows, total)` of one odcloud response page."""
    if not isinstance(payload, dict):
        raise ValueError('unexpected_payload')
    total = payload.get('matchCount')
    total = total if isinstance(total, int) else payload.get('totalCount')
    return rows_of(payload.get('data')), total if isinstance(total, int) else None


def parse_services(rows, fetched_at):
    out = []
    for row in rows:
        native, title = text_of(row, '서비스ID'), clean(text_of(row, '서비스명'))
        if not native or not title:
            continue
        deadline_text = clean(text_of(row, '신청기한'))
        opens_at, deadline = parse_period(deadline_text)
        target, criteria = clean(text_of(row, '지원대상')), clean(text_of(row, '선정기준'))
        if '전국' in title or '전국' in target:
            regions, hints = ['전국'], []
        else:
            regions = unique(regions_in(title) + regions_in(text_of(row, '소관기관명')))
            hints = [region for region in regions_in(target) if region not in regions]
            if not regions and not hints and clean(text_of(row, '소관기관유형')) == '중앙행정기관':
                regions = ['전국']  # a ministry's service that names no region anywhere is nationwide
        eligibility = '\n'.join(part for part in (f'지원대상: {target}' if target else '',
                                                  f'선정기준: {criteria}' if criteria else '') if part)
        out.append(item(
            SITE, native, fetched_at, title=title, org=clean(text_of(row, '소관기관명')) or None,
            category=clean(text_of(row, '서비스분야')) or None,
            summary=clean(text_of(row, '지원내용', '서비스목적요약'))[:600] or None,
            url=text_of(row, '상세조회URL') or None, opens_at=opens_at, deadline=deadline,
            deadline_text=deadline_text or None, raw_eligibility=eligibility or None, recurs=RECURS,
            updated_at=iso_day(text_of(row, '수정일시', '등록일시')),
            conditions={'regions': regions, 'region_hints': hints}))
    return out


def parse_conditions(rows, fetched_at, unknown):
    out = []
    for row in rows:
        native = text_of(row, '서비스ID')
        if not native:
            continue
        flags = {code: flag(row.get(code), unknown) for code in set(LABELS) | set(INCOME) | set(STAGES)}
        occupations = [code for code in OCCUPATION if flags.get(code)]
        labels = restricting(flags)
        out.append(item(SITE, native, fetched_at, condition_codes=labels or None, conditions={
            'age_min': age(row.get('JA0110')), 'age_max': age(row.get('JA0111')),
            # every band set is no income limit, which stays unknown
            'income_bands': [] if all(flags.get(code) for code in INCOME) else
                            [band for code, band in INCOME.items() if flags.get(code)],
            'student': True if occupations == ['JA0320'] else None,
            'jobseeker': True if occupations == ['JA0327'] else None,
            'startup_stage': [stage for code, stage in STAGES.items() if flags.get(code)]}))
    return out


def _rows(ctx, endpoint):
    """Every row of one list, or ValueError when it ends before its stated total."""
    key, rows = service_key(ctx.key), []
    for page in range(1, MAX_PAGES + 1):
        payload = ctx.http.get_json(f'{BASE}/{endpoint}', {'serviceKey': key, 'page': page, 'perPage': PER_PAGE,
                                                           'returnType': 'JSON'}, secrets=(ctx.key, key))
        found, total = page_of(payload)
        rows.extend(found)
        if total is None:
            raise ValueError('no_total')
        if len(rows) >= total:
            return rows
        if not found:
            break
    raise ValueError('short_list')


def fetch(ctx):
    unknown = set()
    services = parse_services(_rows(ctx, 'serviceList'), ctx.now_iso)
    listed = {record['id'] for record in services}
    found = [record for record in parse_conditions(_rows(ctx, 'supportConditions'), ctx.now_iso, unknown)
             if record['id'] in listed]
    ctx.cursor.clear()
    ctx.cursor['unknown_flag_values'] = sorted(unknown)[:10]
    return services + found
