"""온통청년 youth policies (key `youthcenter`, sent as `apiKeyNm`).

Request and output fields follow the official spec (youthcenter.go.kr OPEN API 「청년정책 API」) and
the codes its 코드정의서 (`API코드정보.xlsx`) defines. Every page is read, so the listing is complete:
a policy whose application ended (신청기간구분 `마감`, or a 특정기간 whose last day has passed — most
local bodies leave those on the list) is kept only when another round is expected (`recurrence`);
otherwise it is left out and therefore closes.

Two readings checked against the site's own policy pages, not the spec:
- `sprtTrgtAgeLmtYn = Y` shows as 「연령 제한없음」 even when ages are filled in; `N` shows the ages.
- `zipCd` lists the 법정 시군구 codes a policy is open to. A province counts as whole when the policy
  lists as many of its codes as the most any policy in the same fetch lists (the nationwide
  policies list them all), so no code table is kept here.
"""
import re
from collections import defaultdict
from datetime import date

from ..model import SIDO, clean, item, recent, unique
from .base import text_of

NAME = 'youthcenter'
SITE = 'youthcenter'
LABEL = '온통청년 청년정책'
KEY = 'youthcenter'
COMPLETE = True
URL = 'https://www.youthcenter.go.kr/go/ythip/getPlcy'
VIEW = 'https://www.youthcenter.go.kr/youthPolicy/ythPlcyTotalSearch/ythPlcyDetail/{}'
PER_PAGE = 100
MAX_PAGES = 100

# 시·도 part (first two digits) of a 법정 시군구 code. 51 and 52 are the 특별자치도 codes that replaced
# 42 and 45; 12 is 전남광주통합특별시 (seen in the data with that registering body).
SIDO_CODE = {'11': ('서울',), '26': ('부산',), '27': ('대구',), '28': ('인천',), '29': ('광주',), '30': ('대전',),
             '31': ('울산',), '36': ('세종',), '41': ('경기',), '42': ('강원',), '43': ('충북',), '44': ('충남',),
             '45': ('전북',), '46': ('전남',), '47': ('경북',), '48': ('경남',), '50': ('제주',), '51': ('강원',),
             '52': ('전북',), '12': ('전남', '광주')}
CLOSED = '0057003'  # 신청기간구분: 마감
ROLLING = '0057002'  # 상시
MARRIAGE = {'0055001': '기혼', '0055002': '미혼'}
MAJOR = {'0011001': '인문계열', '0011002': '사회계열', '0011003': '상경계열', '0011004': '이학계열',
         '0011005': '공학계열', '0011006': '예체능계열', '0011007': '농산업계열', '0011008': '전공 기타'}
JOB = {'0013001': '재직자', '0013002': '자영업자', '0013003': '미취업자', '0013004': '프리랜서',
       '0013005': '일용근로자', '0013006': '(예비)창업자', '0013007': '단기근로자', '0013008': '영농종사자',
       '0013009': '취업 상태 기타'}
SCHOOL = {'0049001': '고졸 미만', '0049002': '고교 재학', '0049003': '고졸 예정', '0049004': '고교 졸업',
          '0049005': '대학 재학', '0049006': '대졸 예정', '0049007': '대학 졸업', '0049008': '석·박사',
          '0049009': '학력 기타'}
SPECIAL = {'0014001': '중소기업', '0014002': '여성', '0014003': '기초생활수급자', '0014004': '한부모가정',
           '0014005': '장애인', '0014006': '농업인', '0014007': '군인', '0014008': '지역인재', '0014009': '특화 요건 기타'}
STUDENT = {'0049005', '0049006'}  # 대학 재학, 대졸 예정: only a current student fits
BUSINESS = {'0013002': '창업(영업중)', '0013006': '예비창업'}
FULL_NAMES = sorted(((name, short) for short, names in SIDO.items() for name in names), key=lambda pair: -len(pair[0]))
LOCAL = re.compile(r'\s*([가-힣]{1,4}[시군구])(?![가-힣])')


# Words that say a program repeats. The second set counts only in the 사업기간 note, where it describes
# the program; in a description `매월` is usually how often money is paid.
REPEATS = re.compile(r'매년|해마다|연례|매\s*분기|분기별|분기마다|반기별|연\s*[2-9]\s*회')
REPEATS_NOTE = re.compile(r'연중|상시|계속|매월|매달')
RENEWAL_DAYS = 90  # a yearly program's new notice may come this long after its 사업기간 ended


def codes(row, name):
    return [code for code in re.split(r'\s*,\s*', text_of(row, name)) if code]


def _ymd(value):
    return f'{value[:4]}-{value[4:6]}-{value[6:8]}'


def period(text):
    """`(opens_at, deadline)` from `aplyYmd` such as `20261210 ~ 20261229`."""
    found = re.findall(r'(?<!\d)(20\d{6})(?!\d)', text or '')
    return (_ymd(found[0]), _ymd(found[-1])) if len(found) >= 2 else (None, None)


def recurrence(row, deadline, today):
    """Why another application round is expected after this one ended, or None: the text says the
    program repeats, or its 사업기간 is still running or ended only just now (`today` is a date)."""
    if not recent(deadline or text_of(row, 'lastMdfcnDt')[:10], today):
        return None
    note = clean(text_of(row, 'bizPrdEtcCn'))
    text = ' '.join([note] + [clean(text_of(row, name)) for name in ('plcyNm', 'plcyExplnCn', 'plcySprtCn',
                                                                     'plcyAplyMthdCn', 'etcMttrCn')])
    word = REPEATS.search(text) or REPEATS_NOTE.search(note)
    if word:
        return f'공고에 「{word.group(0)}」'
    end = text_of(row, 'bizPrdEndYmd')
    end = _ymd(end) if re.fullmatch(r'20\d{6}', end) else None
    if end and end >= today.isoformat():
        return f'사업 기간 {end}까지'
    if recent(end, today, RENEWAL_DAYS):
        return f'사업 기간이 {end}에 끝남, 새 공고 확인'
    return None


def age(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 100 else None


def local_area(names, short):
    """`'<short> <시·군·구>'` when one of the registering bodies is a city, county or district of
    that province (`부산광역시 사하구 경제환경국` -> `부산 사하구`), else None."""
    for text in names:
        text = clean(text)
        for name, owner in FULL_NAMES:
            if owner == short and text.startswith(name):
                match = LOCAL.match(text, len(name))
                if match:
                    return f'{short} {match.group(1)}'
    return None


def full_counts(rows):
    """For each 시·도 code, the most of its 시군구 codes any one policy lists."""
    best = defaultdict(int)
    for row in rows:
        per = defaultdict(set)
        for code in codes(row, 'zipCd'):
            per[code[:2]].add(code)
        for prefix, found in per.items():
            best[prefix] = max(best[prefix], len(found))
    return best


def regions(row, full):
    """`(regions, partial)`: the provinces and cities a policy is open to, and the provinces it
    covers only in part without a nameable city (the region is then not known to be province-wide)."""
    per = defaultdict(set)
    for code in codes(row, 'zipCd'):
        if code[:2] in SIDO_CODE:
            per[code[:2]].add(code)
    names = [text_of(row, name) for name in ('sprvsnInstCdNm', 'rgtrInstCdNm', 'rgtrUpInstCdNm', 'operInstCdNm')]
    found, partial = [], []
    for prefix, listed in per.items():
        shorts = SIDO_CODE[prefix]
        if len(listed) >= full[prefix]:
            found.extend(shorts)
            continue
        area = local_area(names, shorts[0]) if len(shorts) == 1 and len(per) == 1 else None
        if area:
            found.append(area)
        else:
            found.extend(shorts)
            partial.extend(shorts)
    if set(found) >= set(SIDO):
        return ['전국'], []
    return unique(found), unique(partial)


def labels(row):
    """Requirements the profile cannot decide, as reader labels; plus the conditions it can."""
    out, conditions = [], {}
    if text_of(row, 'mrgSttsCd') in MARRIAGE:
        out.append(MARRIAGE[text_of(row, 'mrgSttsCd')])
    earn = text_of(row, 'earnCndSeCd')
    if earn == '0043002':
        out.append('연소득 조건')
    elif earn == '0043003':
        out.append('소득 조건')
    out += [MAJOR[code] for code in codes(row, 'plcyMajorCd') if code in MAJOR]
    jobs = set(codes(row, 'jobCd')) - {'0013010'}
    if jobs and jobs <= set(BUSINESS):
        conditions['startup_stage'] = [BUSINESS[code] for code in sorted(jobs, reverse=True)]
    else:
        out += [JOB[code] for code in codes(row, 'jobCd') if code in JOB]
    school = set(codes(row, 'schoolCd')) - {'0049010'}
    if school and school <= STUDENT:
        conditions['student'] = True
    else:
        out += [SCHOOL[code] for code in codes(row, 'schoolCd') if code in SCHOOL]
    out += [SPECIAL[code] for code in codes(row, 'sbizCd') if code in SPECIAL]
    return out, conditions


def eligibility(row):
    lines = []
    if text_of(row, 'sprtTrgtAgeLmtYn') == 'N' and (age(row.get('sprtTrgtMinAge')) or age(row.get('sprtTrgtMaxAge'))):
        lines.append(f"연령: {text_of(row, 'sprtTrgtMinAge')}~{text_of(row, 'sprtTrgtMaxAge')}세")
    if text_of(row, 'earnCndSeCd') == '0043002':
        lines.append(f"소득: 연소득 {text_of(row, 'earnMinAmt') or '?'}~{text_of(row, 'earnMaxAmt') or '?'}(단위 미표기)")
    for label, name in (('소득', 'earnEtcCn'), ('추가 자격', 'addAplyQlfcCndCn'), ('참여 제한', 'ptcpPrpTrgtCn'),
                        ('신청 방법', 'plcyAplyMthdCn'), ('심사', 'srngMthdCn'), ('제출 서류', 'sbmsnDcmntCn')):
        if text_of(row, name):
            lines.append(f'{label}: {clean(text_of(row, name))}')
    return '\n'.join(lines) or None


def parse(rows, fetched_at, today):
    """Items from every page's rows (the province coverage needs all of them); `today` is an ISO date."""
    full, out = full_counts(rows), []
    for row in rows:
        number, title = text_of(row, 'plcyNo'), clean(text_of(row, 'plcyNm'))
        kind = text_of(row, 'aplyPrdSeCd')
        if not number or not title:
            continue
        opens_at, deadline = period(text_of(row, 'aplyYmd'))
        ended = kind == CLOSED or bool(deadline and deadline < today)
        recurs = recurrence(row, deadline, date.fromisoformat(today))
        if ended and not recurs:
            continue
        found, partial = regions(row, full)
        extra, known = labels(row)
        if partial:
            extra.append(f'{", ".join(partial)} 일부 시·군만')
        limited = text_of(row, 'sprtTrgtAgeLmtYn') == 'N'
        out.append(item(
            SITE, number, fetched_at, title=title,
            org=clean(text_of(row, 'sprvsnInstCdNm', 'rgtrInstCdNm')) or None,
            category=clean(' · '.join(filter(None, (text_of(row, 'lclsfNm'), text_of(row, 'mclsfNm'))))) or None,
            summary=clean(' '.join(filter(None, (text_of(row, 'plcyExplnCn'), text_of(row, 'plcySprtCn')))))[:600] or None,
            url=VIEW.format(number),
            apply_url=text_of(row, 'aplyUrlAddr') or None,
            opens_at=opens_at, deadline=deadline,
            deadline_text='상시' if kind == ROLLING else text_of(row, 'aplyYmd') or None,
            raw_eligibility=eligibility(row),
            updated_at=text_of(row, 'lastMdfcnDt')[:10] or None,
            condition_codes=extra or None, recurs=recurs, apply_closed=kind == CLOSED,
            conditions=dict(known, regions=found,
                            age_min=age(row.get('sprtTrgtMinAge')) if limited else None,
                            age_max=age(row.get('sprtTrgtMaxAge')) if limited else None)))
    return out


def page_of(payload):
    """`(rows, total)` from one response."""
    if not isinstance(payload, dict) or not isinstance(payload.get('result'), dict):
        raise ValueError('unexpected_payload')
    result = payload['result']
    rows = [row for row in result.get('youthPolicyList') or [] if isinstance(row, dict)]
    total = str((result.get('pagging') or {}).get('totCount', ''))
    return rows, int(total) if total.isdigit() else None


def fetch(ctx):
    rows, first = [], None
    for page in range(1, MAX_PAGES + 1):
        payload = ctx.http.get_json(URL, {'apiKeyNm': ctx.key, 'pageNum': page, 'pageSize': PER_PAGE,
                                          'rtnType': 'json'}, secrets=ctx.secrets)
        found, total = page_of(payload)
        if not found or (page > 1 and text_of(found[0], 'plcyNo') == first):
            break
        first = text_of(found[0], 'plcyNo')
        rows.extend(found)
        if total is None or page * PER_PAGE >= total:
            break
    return parse(rows, ctx.now_iso, ctx.now.date().isoformat())
