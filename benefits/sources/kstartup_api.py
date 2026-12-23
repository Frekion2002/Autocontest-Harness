"""K-Startup announcements, data.go.kr open API 15125364 (key `data_go_kr`).

Only announcements still recruiting (`rcrt_prgs_yn = Y`) are requested. Items share the RSS feed's
ids (`kstartup-<pbanc_sn>`), so the API fills in what the feed lacks.
"""
import re

from ..common import service_key
from ..model import clean, item, parse_ages, parse_period, regions_from_tokens
from .base import joined, rows_of, text_of

NAME = 'kstartup_api'
SITE = 'kstartup'
LABEL = 'K-Startup 공고(API)'
KEY = 'data_go_kr'
COMPLETE = False
URL = 'https://apis.data.go.kr/B552735/kisedKstartupService02/getAnnouncementInformation02'
VIEW = 'https://www.k-startup.go.kr/web/contents/bizpbanc-ongoing.do?schM=view&id={}'
PER_PAGE = 100
MAX_PAGES = 10


def _ymd(value):
    value = re.sub(r'\D', '', value or '')
    return f'{value[:4]}-{value[4:6]}-{value[6:8]}' if len(value) >= 8 else ''


def stages(text):
    """Startup-stage tokens from `biz_enyy`, e.g. `예비창업자,1년미만,3년미만` -> `예비창업, 1년미만, 3년미만`."""
    out = []
    for token in re.split(r'[,/\s]+', clean(text)):
        if token.startswith('예비'):
            out.append('예비창업')
        elif re.fullmatch(r'\d+년(미만|이하|이상|이내)', token):
            out.append(token)
    return out


def parse(payload, fetched_at):
    """`(items, total)` from one response page."""
    if not isinstance(payload, dict):
        raise ValueError('unexpected_payload')
    data = payload.get('data')
    rows = rows_of(data.get('item') if isinstance(data, dict) else data)
    total = payload.get('matchCount') or payload.get('totalCount')
    out = []
    for row in rows:
        serial = text_of(row, 'pbanc_sn')
        title = clean(text_of(row, 'biz_pbanc_nm', 'intg_pbanc_biz_nm'))
        if not serial or not title:
            continue
        begin, end = _ymd(text_of(row, 'pbanc_rcpt_bgng_dt')), _ymd(text_of(row, 'pbanc_rcpt_end_dt'))
        period = f'{begin} ~ {end}' if begin or end else ''
        opens_at, deadline = parse_period(period)
        age_min, age_max = parse_ages(text_of(row, 'biz_trgt_age'))
        targets = [token for token in re.split(r'\s*,\s*', clean(text_of(row, 'aply_trgt'))) if token]
        eligibility = [f'{label}: {clean(text_of(row, name))}' for label, name in (
            ('신청 대상', 'aply_trgt'), ('대상 내용', 'aply_trgt_ctnt'), ('제외 대상', 'aply_excl_trgt_ctnt'),
            ('창업 기간', 'biz_enyy'), ('대상 연령', 'biz_trgt_age'), ('지역', 'supt_regin'), ('우대', 'prfn_matr'))
            if text_of(row, name)]
        out.append(item(
            SITE, serial, fetched_at, title=title,
            org=joined(text_of(row, 'pbanc_ntrp_nm'), text_of(row, 'sprv_inst')),
            category=text_of(row, 'supt_biz_clsfc') or None,
            summary=clean(text_of(row, 'support_ctnt', 'pbanc_ctnt'))[:600] or None,
            url=VIEW.format(serial),
            # The spec labels biz_aply_url "공고 상세 URL" and detl_pg_url "사업 신청 URL"; unverified which is which.
            apply_url=text_of(row, 'biz_aply_url', 'detl_pg_url', 'biz_gdnc_url') or None,
            opens_at=opens_at, deadline=deadline, deadline_text=period or None,
            raw_eligibility='\n'.join(eligibility) or None,
            conditions={'age_min': age_min, 'age_max': age_max,
                        'regions': regions_from_tokens(text_of(row, 'supt_regin')),
                        # Only a call for students alone is a student requirement.
                        'student': True if targets and set(targets) <= {'대학생', '대학원생'} else None,
                        'startup_stage': stages(text_of(row, 'biz_enyy'))}))
    return out, total


def fetch(ctx):
    key = service_key(ctx.key)
    out = []
    for page in range(1, MAX_PAGES + 1):
        payload = ctx.http.get_json(URL, {'serviceKey': key, 'page': page, 'perPage': PER_PAGE, 'returnType': 'json',
                                          'cond[rcrt_prgs_yn::EQ]': 'Y'}, secrets=(ctx.key, key))
        rows, total = parse(payload, ctx.now_iso)
        out.extend(rows)
        if not rows or not isinstance(total, int) or page * PER_PAGE >= total:
            break
    return out
