"""기업마당 support programs, open API (key `bizinfo`, sent as `crtfcKey`).

The documented JSON example is not strict JSON, so a response that does not parse is reported as
an error rather than repaired. Field names follow the API document, with the RSS-style names
(`seq`, `title`, `author`, `reqstDt`, ...) as fallbacks. Items share the list page's ids.
"""
import re

from ..model import clean, iso_day, item, parse_period, regions_from_org, regions_from_tokens, regions_in, unique
from .base import joined, rows_of, text_of

NAME = 'bizinfo_api'
SITE = 'bizinfo'
LABEL = '기업마당 지원사업(API)'
KEY = 'bizinfo'
COMPLETE = False
URL = 'https://www.bizinfo.go.kr/uss/rss/bizinfoApi.do'
DETAIL = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId={}'


def parse(payload, fetched_at):
    if not isinstance(payload, dict):
        raise ValueError('unexpected_payload')
    array = payload.get('jsonArray')
    rows = rows_of(array.get('item') if isinstance(array, dict) else array)
    out = []
    for row in rows:
        native = text_of(row, 'pblancId', 'seq')
        title = clean(text_of(row, 'pblancNm', 'title'))
        if not re.fullmatch(r'PBLN_\d+', native) or not title:
            continue
        period = clean(text_of(row, 'reqstBeginEndDe', 'reqstDt'))
        opens_at, deadline = parse_period(period)
        owner = clean(text_of(row, 'jrsdInsttNm', 'author'))
        target = clean(text_of(row, 'trgetNm'))
        if '전국' in title or '전국' in target:
            regions, hints = ['전국'], []
        else:
            regions = unique(regions_in(title) + regions_from_org(owner))
            hints = [region for region in regions_from_tokens(text_of(row, 'hashTags')) if region not in regions]
        out.append(item(
            SITE, native, fetched_at, title=title,
            org=joined(owner, clean(text_of(row, 'excInsttNm'))),
            category=clean(text_of(row, 'pldirSportRealmLclasCodeNm', 'lcategory')) or None,
            summary=clean(text_of(row, 'bsnsSumryCn', 'description'))[:600] or None,
            url=DETAIL.format(native), apply_url=text_of(row, 'rceptEngnHmpgUrl') or None,
            opens_at=opens_at, deadline=deadline, deadline_text=period or None,
            raw_eligibility=f'지원 대상: {target}' if target else None,
            updated_at=iso_day(text_of(row, 'creatPnttm', 'pubDate')),
            conditions={'regions': regions, 'region_hints': hints}))
    return out


def fetch(ctx):
    payload = ctx.http.get_json(URL, {'crtfcKey': ctx.key, 'dataType': 'json', 'searchCnt': 0}, secrets=ctx.secrets)
    return parse(payload, ctx.now_iso)
