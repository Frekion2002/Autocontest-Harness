"""Benefits collector sources (`python3 -B -m benefits collect`): parsers, polite HTTP, key
redaction, the idempotent merge and per-source failure handling.

Parsers read saved responses under tests/fixtures/benefits_*; the K-Startup feed and the 기업마당
list are cut down from real pages, the API responses are synthetic and shaped per the published
specs. Requests go to a scripted opener: nothing touches the network.
"""
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benefits import common, match, model  # noqa: E402
from benefits.sources import (bizinfo_api, bizinfo_list, collect, gov24, kstartup_api,  # noqa: E402
                              kstartup_rss, youthcenter)

FIXTURES = ROOT / 'tests' / 'fixtures'
KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=KST)
SECRET = 'SeCrEt/Key+1=='


def fixture(name, mode='rb'):
    return (FIXTURES / name).read_bytes() if mode == 'rb' else (FIXTURES / name).read_text(encoding='utf-8')


class Response:
    def __init__(self, body, content_type):
        self.body, self.headers = body, {'Content-Type': content_type}

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Opener:
    """Routes `host/path` to `(body, content type)`, an exception, or a callable(query) returning
    one of those. Every requested URL is recorded."""

    def __init__(self, routes):
        self.routes, self.calls = dict(routes), []

    def __call__(self, request, timeout):
        url = request.full_url
        self.calls.append(url)
        parts = urlsplit(url)
        route = self.routes.get(parts.netloc + parts.path)
        if route is None:
            raise urllib.error.URLError('no route')
        result = route(parse_qs(parts.query)) if callable(route) else route
        if isinstance(result, BaseException):
            raise result
        body, content_type = result
        return Response(body if isinstance(body, bytes) else body.encode('utf-8'), content_type)


def http(opener):
    return common.Http(min_interval=0, backoff=(0, 0), opener=opener, sleep=lambda _: None)


RSS = 'www.k-startup.go.kr/web/contents/rss/bizpbanc-ongoing.do'
LIST = 'www.bizinfo.go.kr/sii/siia/selectSIIA200View.do'
KAPI = 'apis.data.go.kr/B552735/kisedKstartupService02/getAnnouncementInformation02'


YC = 'www.youthcenter.go.kr/go/ythip/getPlcy'
YC_SIDO = ('11', '26', '27', '28', '29', '30', '31', '41', '43', '44', '46', '47', '48', '50', '51', '52')


def youthcenter_rows():
    """Made-up 온통청년 rows: two 시군구 codes per province (세종 has one), so listing both is the whole province."""
    every = ','.join([f'{prefix}{tail}' for prefix in YC_SIDO for tail in ('110', '140')] + ['36110'])
    base = {'aplyPrdSeCd': '0057001', 'aplyYmd': '20261201 ~ 20261231', 'sprtTrgtAgeLmtYn': 'Y',
            'sprtTrgtMinAge': '0', 'sprtTrgtMaxAge': '0', 'mrgSttsCd': '0055003', 'earnCndSeCd': '0043001',
            'plcyMajorCd': '0011009', 'jobCd': '0013010', 'schoolCd': '0049010', 'sbizCd': '0014010'}
    rows = [
        {'plcyNm': '전국 청년 지원', 'sprvsnInstCdNm': '한국콘텐츠진흥원', 'zipCd': every},
        {'plcyNm': '구 청년 지원', 'sprvsnInstCdNm': '국토교통부', 'rgtrInstCdNm': '부산광역시 사하구 경제환경국',
         'zipCd': '26110'},
        {'plcyNm': '군 청년 지원', 'sprvsnInstCdNm': '지역경제과', 'rgtrInstCdNm': '청년정책과', 'zipCd': '44110'},
        {'plcyNm': '대학생 창업', 'sprvsnInstCdNm': '경기도', 'zipCd': '41110,41140', 'sprtTrgtAgeLmtYn': 'N',
         'sprtTrgtMinAge': '19', 'sprtTrgtMaxAge': '34', 'schoolCd': '0049005,0049006', 'jobCd': '0013006',
         'aplyYmd': '20261210 ~ 20270115'},
        {'plcyNm': '마감된 정책', 'aplyPrdSeCd': '0057003', 'aplyYmd': '', 'zipCd': '11110'},
        {'plcyNm': '조건 많은 정책', 'aplyPrdSeCd': '0057002', 'aplyYmd': '', 'sprtTrgtMinAge': '15',
         'sprtTrgtMaxAge': '40', 'mrgSttsCd': '0055002', 'earnCndSeCd': '0043003', 'jobCd': '0013003',
         'schoolCd': '0049005,0049007', 'sbizCd': '0014001', 'zipCd': '11110,11140'},
        {'plcyNm': '세종 청년 지원', 'sprvsnInstCdNm': '세종특별자치시', 'zipCd': '36110'},
    ]
    return [dict(base, plcyNo=f'P{number}', **row) for number, row in enumerate(rows, 1)]


def keyless_routes(rss=None, listing=None):
    return {RSS: rss or (fixture('benefits_kstartup.xml'), 'application/rss+xml;charset=UTF-8'),
            LIST: listing or (lambda query: (fixture('benefits_bizinfo_list.html', 'r') if query['cpage'] == ['1']
                                             else '<table><tbody></tbody></table>', 'text/html;charset=UTF-8'))}


def listing(*rows):
    """A 기업마당 list page with `(number, 신청기간)` rows."""
    cells = ''.join(f'<tr><td>1</td><td>경영</td><td><a href="/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_{number:015d}">'
                    f'공고 {number}</a></td><td>{period}</td><td>중소벤처기업부</td><td>기관</td><td>2026-11-01</td>'
                    f'<td>0</td></tr>' for number, period in rows)
    return f'<table><tbody>{cells}</tbody></table>'


def pages(*contents):
    """A list route serving `contents` as pages 1, 2, ... and an empty page after them."""
    return lambda query: (contents[int(query['cpage'][0]) - 1] if int(query['cpage'][0]) <= len(contents)
                          else listing(), 'text/html;charset=UTF-8')


class ParserTest(unittest.TestCase):
    def test_kstartup_rss(self):
        items = kstartup_rss.parse(fixture('benefits_kstartup.xml'), 'now')
        self.assertEqual(len(items), 5)
        first = items[0]
        self.assertEqual(first['id'], 'kstartup-173424')
        self.assertIn('"BioLink Starup Hub"', first['title'])  # escaped twice in the feed
        self.assertEqual(first['url'], 'https://www.k-startup.go.kr/web/contents/bizpbanc-ongoing.do?schM=view&id=173424')
        self.assertEqual(first['updated_at'], '2025-05-23')  # 15:00 GMT is midnight in Korea
        self.assertIsNone(first['deadline'])
        self.assertEqual(items[2]['title'], 'SK하이닉스청년창업파크 입주기업 모집(상시모집)')
        self.assertEqual(items[1]['conditions']['regions'], [], 'an association name is not a region')
        self.assertEqual(items[3]['conditions']['regions'], ['경기'])
        self.assertNotIn('담당자', json.dumps(items, ensure_ascii=False), 'author names are not kept')

    def test_rss_rejects_a_dtd(self):
        with self.assertRaises(ValueError):
            kstartup_rss.parse(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss/>', 'now')

    def test_bizinfo_list(self):
        items = bizinfo_list.parse(fixture('benefits_bizinfo_list.html', 'r'), 'now')
        self.assertEqual([record['id'] for record in items], [
            'bizinfo-PBLN_000000000128522', 'bizinfo-PBLN_000000000128521', 'bizinfo-PBLN_000000000128520',
            'bizinfo-PBLN_000000000128519', 'bizinfo-PBLN_000000000128509'])
        first, rolling, daegu, gunpo, merged = items
        self.assertEqual((first['opens_at'], first['deadline']), ('2026-12-23', '2026-12-28'))
        self.assertEqual(first['org'], '고용노동부 · 한국산업인력공단')
        self.assertEqual(first['category'], '인력')
        self.assertEqual(first['updated_at'], '2026-12-23')
        self.assertEqual(first['url'], 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_000000000128522')
        self.assertEqual((rolling['deadline'], rolling['deadline_text']), (None, '예산 소진시까지'))
        self.assertTrue(model.is_rolling(rolling['deadline_text']))
        self.assertIn('대구 달성군', daegu['conditions']['regions'])
        self.assertIn('경기 군포시', gunpo['conditions']['regions'])
        self.assertEqual(merged['conditions']['regions'], ['전남', '광주'])

    def test_kstartup_api(self):
        items, total = kstartup_api.parse(json.loads(fixture('benefits_kstartup_api.json', 'r')), 'now')
        self.assertEqual(total, 3)
        hiring, pre, student = items
        self.assertEqual(hiring['id'], 'kstartup-176224', 'the same id as the RSS item')
        self.assertEqual((hiring['opens_at'], hiring['deadline']), ('2026-02-06', '2027-01-31'))
        self.assertEqual(hiring['conditions']['regions'], ['경기'])
        self.assertEqual(hiring['org'], '경기경영자총협회 · 고용노동부')
        self.assertEqual((pre['conditions']['age_min'], pre['conditions']['age_max']), (None, None),
                         'every age band listed means no stated age limit, which stays unknown')
        self.assertEqual(pre['conditions']['startup_stage'], ['예비창업'])
        self.assertIsNone(pre['conditions']['student'], '일반인 and 대학생 is not a student requirement')
        self.assertEqual((student['conditions']['age_min'], student['conditions']['age_max']), (19, 34))
        self.assertTrue(student['conditions']['student'])
        self.assertEqual(student['deadline'], '2027-01-15')
        self.assertIn('창업 기간: 1년미만,3년미만', student['raw_eligibility'])

    def test_bizinfo_api(self):
        items = bizinfo_api.parse(json.loads(fixture('benefits_bizinfo_api.json', 'r')), 'now')
        gunpo, voucher, legacy = items
        self.assertEqual(gunpo['summary'], '군포시 소재 중소기업에 육성자금을 융자 지원합니다.')
        self.assertTrue(model.is_rolling(gunpo['deadline_text']))
        self.assertEqual(gunpo['updated_at'], '2026-12-23')
        self.assertEqual((voucher['opens_at'], voucher['deadline']), ('2027-01-02', '2027-01-31'))
        self.assertEqual(voucher['apply_url'], 'https://example.org/voucher')
        self.assertEqual(legacy['id'], 'bizinfo-PBLN_000000000130002')
        self.assertEqual(legacy['conditions']['regions'], ['부산'])

    def test_gov24(self):
        services = gov24.parse_services(gov24.page_of(json.loads(fixture('benefits_gov24_list.json', 'r')))[0], 'now')
        unknown = set()
        found = gov24.parse_conditions(
            gov24.page_of(json.loads(fixture('benefits_gov24_conditions.json', 'r')))[0], 'now', unknown)
        rent, basic = services
        self.assertEqual((rent['opens_at'], rent['deadline']), ('2026-03-02', '2027-02-26'))
        self.assertEqual(rent['updated_at'], '2026-12-01')
        self.assertEqual(basic['conditions']['regions'], ['경기'])
        self.assertTrue(model.is_rolling(basic['deadline_text']))
        rent_conditions, basic_conditions = found
        self.assertEqual(rent_conditions['conditions']['income_bands'], ['0-50', '51-75'])
        self.assertIsNone(rent_conditions['conditions']['student'], 'several occupation flags are alternatives')
        self.assertIn('1인가구', rent_conditions['condition_codes'])
        self.assertTrue(basic_conditions['conditions']['student'])
        self.assertEqual(unknown, {'MAYBE'}, 'an unverified flag form is reported, not guessed')
        store = {}
        model.merge(store, services + found, 'gov24', 'now')
        self.assertEqual(store['gov24-000000465790']['conditions']['age_max'], 34)
        self.assertEqual(store['gov24-000000465790']['title'], '청년 월세 한시 특별지원')

    def test_free_text_regions_are_only_hints(self):
        rows = [{'서비스ID': '1', '서비스명': '협력사 상생 지원', '소관기관명': '산업통상자원부',
                 '소관기관유형': '중앙행정기관', '지원대상': '서울 소재 기업 지원, 부산광역시 소재 협력사 포함'},
                {'서비스ID': '2', '서비스명': '청년 교통비 지원', '소관기관명': '경기도 성남시',
                 '지원대상': '전국 만 19~34세 청년'}]
        partner, nationwide = gov24.parse_services(rows, 'now')
        self.assertEqual((partner['conditions']['regions'], partner['conditions']['region_hints']), ([], ['부산']))
        self.assertEqual((nationwide['conditions']['regions'], nationwide['conditions']['region_hints']), (['전국'], []))
        voucher = bizinfo_api.parse(json.loads(fixture('benefits_bizinfo_api.json', 'r')), 'now')[1]
        self.assertEqual((voucher['conditions']['regions'], voucher['conditions']['region_hints']), ([], ['전국']),
                         'a hashtag is a hint')
        result = match.evaluate(partner, {'sido': '경기', 'birth_year': 2000}, NOW.date())
        self.assertNotEqual(result['verdict'], match.NO)
        self.assertIn('지원 지역(공고 본문에 부산 언급)', result['checks'])

    def test_gov24_ministry_without_region_is_nationwide(self):
        rows = [{'서비스ID': '1', '서비스명': '근로장려금', '소관기관명': '국세청', '소관기관유형': '중앙행정기관',
                 '지원대상': '근로소득이 있는 가구'},
                {'서비스ID': '2', '서비스명': '학자금 대출', '소관기관명': '한국장학재단', '소관기관유형': '공공기관',
                 '지원대상': '대학생'}]
        ministry, agency = gov24.parse_services(rows, 'now')
        self.assertEqual(ministry['conditions']['regions'], ['전국'])
        self.assertEqual(agency['conditions']['regions'], [], 'only a central ministry is taken as nationwide')

    def test_gov24_a_group_with_every_flag_set_restricts_nothing(self):
        household = {code: 'Y' for code in gov24.LABELS if code.startswith('JA04')}
        rows = [dict(household, 서비스ID='1', JA0101='Y', JA0102='Y', JA0313='Y'),
                dict(household, 서비스ID='2', JA0412='N')]
        farmer, some = gov24.parse_conditions(rows, 'now', set())
        self.assertEqual(farmer['condition_codes'], ['농업인'])
        self.assertNotIn('무주택세대', some['condition_codes'])
        self.assertIn('1인가구', some['condition_codes'], 'a group missing one flag still restricts')
        result = match.evaluate(dict(farmer, title='농업인 지원', conditions=dict(farmer['conditions'], regions=['전국'])),
                                {'birth_year': 2000, 'homeless': True}, NOW.date())
        self.assertEqual(result['verdict'], match.CHECK, 'being 무주택 does not satisfy a 농업인 service')
        bands = gov24.parse_conditions([dict({code: 'Y' for code in gov24.INCOME}, 서비스ID='3')], 'now', set())[0]
        self.assertEqual(bands['conditions']['income_bands'], [], 'every band set is no income limit')

    def test_an_adult_age_bound_alone_is_not_who_it_is_for(self):
        record = model.item('gov24', '9', 'now', title='전역예정장병 취업활동지원',
                            conditions={'regions': ['전국'], 'age_min': 18}, deadline_text='상시신청')
        result = match.evaluate(record, {'birth_year': 2000}, NOW.date())
        self.assertEqual(result['verdict'], match.CHECK)
        self.assertIn('지원 대상(목록 조건이 성인 나이·전체 업력처럼 넓어 대상인지 모름, 공고문 확인)', result['checks'])
        record['conditions']['age_max'] = 34
        self.assertEqual(match.evaluate(record, {'birth_year': 2000}, NOW.date())['verdict'], match.CAN)

    def test_a_household_match_does_not_cover_other_requirements(self):
        record = model.item('gov24', '8', 'now', title='보훈가족 심리재활', deadline_text='상시신청',
                            conditions={'regions': ['전국'], 'age_min': 19, 'age_max': 34},
                            condition_codes=['국가보훈대상자', '무주택세대'])
        result = match.evaluate(record, {'birth_year': 2000, 'homeless': True}, NOW.date())
        self.assertEqual(result['verdict'], match.CHECK)
        record['condition_codes'] = ['무주택세대', '1인가구']
        self.assertEqual(match.evaluate(record, {'birth_year': 2000, 'homeless': True}, NOW.date())['verdict'], match.CAN)

    def test_gov24_age_sentinels_are_unknown(self):
        rows = [{'서비스ID': '1', 'JA0110': 0, 'JA0111': 0}, {'서비스ID': '2', 'JA0110': '0', 'JA0111': 120},
                {'서비스ID': '3', 'JA0110': 19, 'JA0111': 99}]
        found = gov24.parse_conditions(rows, 'now', set())
        self.assertEqual([(row['conditions']['age_min'], row['conditions']['age_max']) for row in found],
                         [(None, None), (None, None), (19, 99)], '0 and 100+ mean no age stated')
        found[0].update(title='나이 칸이 0인 서비스', conditions=dict(found[0]['conditions'], regions=['전국']))
        result = match.evaluate(found[0], {'birth_year': 2000}, NOW.date())
        self.assertNotEqual(result['verdict'], match.NO)


    def test_youthcenter(self):
        rows = youthcenter_rows() + [{'plcyNo': 'P8', 'plcyNm': '지난 정책', 'aplyPrdSeCd': '0057001',
                                        'aplyYmd': '20260301 ~ 20260331', 'zipCd': '11110'}]
        found = {record['id']: record for record in youthcenter.parse(rows, 'now', NOW.date().isoformat())}
        self.assertNotIn('youthcenter-P5', found, 'an ended application period is not listed')
        self.assertNotIn('youthcenter-P8', found, 'nor one whose last day has passed')
        national, district, part, student, other, sejong = (found[f'youthcenter-P{n}'] for n in (1, 2, 3, 4, 6, 7))
        self.assertEqual(national['conditions']['regions'], ['전국'])
        self.assertEqual(district['conditions']['regions'], ['부산 사하구'])
        self.assertEqual(part['conditions']['regions'], ['충남'])
        self.assertIn('충남 일부 시·군만', part['condition_codes'])
        self.assertEqual(sejong['conditions']['regions'], ['세종'], 'one code can be the whole province')
        self.assertEqual(student['conditions']['regions'], ['경기'])
        self.assertEqual((student['conditions']['age_min'], student['conditions']['age_max']), (19, 34))
        self.assertTrue(student['conditions']['student'])
        self.assertEqual(student['conditions']['startup_stage'], ['예비창업'])
        self.assertEqual((student['opens_at'], student['deadline']), ('2026-12-10', '2027-01-15'))
        self.assertEqual(student['url'], youthcenter.VIEW.format('P4'))
        self.assertEqual((other['conditions']['age_min'], other['conditions']['age_max']), (None, None),
                         'Y shows as no age limit on the site, whatever the age fields hold')
        self.assertTrue(model.is_rolling(other['deadline_text']))
        self.assertEqual(other['condition_codes'], ['미혼', '소득 조건', '미취업자', '대학 재학', '대학 졸업', '중소기업'])
        self.assertIsNone(other['conditions']['student'], 'a graduate may apply too')
        home = {'sido': '경기', 'city': '고양시', 'birth_year': 2000, 'student': False}
        self.assertEqual(match.evaluate(district, home, NOW.date())['verdict'], match.NO)
        self.assertEqual(match.evaluate(part, home, NOW.date())['verdict'], match.NO)
        result = match.evaluate(part, dict(home, sido='충남', city='아산시'), NOW.date())
        self.assertEqual(result['verdict'], match.CHECK)
        self.assertIn('대상 요건(충남 일부 시·군만)', result['checks'])
        self.assertEqual(match.evaluate(student, home, NOW.date())['verdict'], match.NO)
        self.assertNotEqual(match.evaluate(national, home, NOW.date())['verdict'], match.NO)

    def test_youthcenter_keeps_ended_policies_that_open_again(self):
        def row(number, **known):
            return dict({'plcyNo': number, 'plcyNm': f'정책 {number}', 'aplyPrdSeCd': '0057001', 'zipCd': '11110',
                         'aplyYmd': '20261102 ~ 20261201'}, **known)

        rows = [row('A', bizPrdEndYmd='20261231'), row('B', plcyExplnCn='분기별 25만원 지급', bizPrdEndYmd='20260630'),
                row('C', bizPrdEndYmd='20261130'), row('D', bizPrdEndYmd='20260630'), row('E'),
                row('F', plcyExplnCn='월세를 매월 20만원 지급'), row('G', bizPrdEtcCn='연중 계속'),
                row('H', aplyYmd='20250301 ~ 20250331', plcyExplnCn='매년 모집'),
                row('I', aplyPrdSeCd='0057003', aplyYmd='', bizPrdEndYmd='20271231', lastMdfcnDt='2026-10-16 17:10:36'),
                row('J', aplyPrdSeCd='0057003', aplyYmd='', bizPrdEndYmd='20271231', lastMdfcnDt='2024-10-16 17:10:36')]
        found = {record['id'][-1]: record for record in youthcenter.parse(rows, 'now', NOW.date().isoformat())}
        self.assertEqual(sorted(found), ['A', 'B', 'C', 'G', 'I'])
        self.assertEqual(found['A']['recurs'], '사업 기간 2026-12-31까지')
        self.assertEqual(found['B']['recurs'], '공고에 「분기별」')
        self.assertIn('새 공고 확인', found['C']['recurs'])
        for record in found.values():
            result = match.evaluate(record, {}, NOW.date())
            self.assertTrue(result['next_round'], record['id'])
            self.assertIn('다음 신청 시기', result['checks'])
        reopened = youthcenter.parse([row('I', aplyYmd='20270101 ~ 20270131', bizPrdEndYmd='20271231')], 'now',
                                     NOW.date().isoformat())
        store = {found['I']['id']: found['I']}
        model.merge(store, reopened, 'youthcenter', 'later')
        self.assertFalse(match.evaluate(store['youthcenter-I'], {}, NOW.date())['next_round'], 'open again')


class PeriodTest(unittest.TestCase):
    def test_periods(self):
        cases = {
            '2026-12-23 ~ 2026-12-28': ('2026-12-23', '2026-12-28'),
            '20220727 ~ 20220930': ('2022-07-27', '2022-09-30'),
            '2026.12.31.(수) 18:00까지': (None, '2026-12-31'),
            '~ 20270130': (None, '2027-01-30'),
            '2027. 1. 5.(월) ~ 1. 16.(금)': ('2027-01-05', None),
            '접수 시작 2026-01-05': (None, None),
            '2027-01-10 ~ 2026-12-01': (None, None),
            '2025년 1월1일~12월 10일(예산 소진 시 조기 종료)': ('2025-01-01', None),
            '1차: 2026.3.16.~4.9. 2차: 2026.7.9.~7.27.': (None, None),
            '접수 2026-12-01, 발표 2026-12-20': (None, None),
            '상시': (None, None),
            '예산 소진시까지': (None, None),
            '매년 3월': (None, None),
        }
        for text, expected in cases.items():
            self.assertEqual(model.parse_period(text), expected, text)

    def test_rolling(self):
        for text in ('상시', '상시신청', '연중 수시 접수', '예산 소진시까지', '예산 소진 시까지'):
            self.assertTrue(model.is_rolling(text), text)
        for text in ('접수 시작 2026-01-05', '2026-12-31', '', None):
            self.assertFalse(model.is_rolling(text), text)

    def test_ages(self):
        self.assertEqual(model.parse_ages('만 20세 이상 ~ 만 39세 이하'), (20, 39))
        self.assertEqual(model.parse_ages('만 19~34세'), (19, 34))
        self.assertEqual(model.parse_ages('18세 초과 35세 미만'), (19, 34))
        self.assertEqual(model.parse_ages('만 20세 이상 ~ 만 39세 이하,만 40세 이상'), (20, None))
        self.assertEqual(model.parse_ages('전체'), (None, None))

    def test_regions(self):
        self.assertEqual(model.regions_in('[대구] 달성군 2027년 경영안정자금'), ['대구 달성군'])
        self.assertEqual(model.regions_in('2026년 충청남도 로컬 창업 교육'), ['충남'])
        self.assertEqual(model.regions_in('동국대학교 창업보육센터(서울) 입주기업 모집'), [], 'a campus, not a condition')
        self.assertEqual(model.regions_in('경기 침체 극복 지원'), [])
        self.assertEqual(model.regions_from_org('경기도 고양시'), ['경기 고양시'])
        self.assertEqual(model.regions_from_org('한국산업인력공단'), [])

    def test_listing_regions_city_program_is_not_province_wide(self):
        self.assertEqual(model.listing_regions('[경기] 광명시 상권 지원사업 공고', '경기도 · 기초자치단체'),
                         ['경기 광명시'])
        self.assertEqual(model.listing_regions('[경기] 수출 지원사업 공고', '경기도 · 경기도경제과학진흥원'),
                         ['경기'])
        self.assertEqual(model.listing_regions('수출 지원사업 공고', '경기도 고양시'), ['경기 고양시'])
        self.assertEqual(model.regions_from_tokens('서울, 경기'), ['서울', '경기'])


class HttpTest(unittest.TestCase):
    def test_spacing_per_host(self):
        clock, slept = {'t': 0.0}, []

        def sleep(seconds):
            slept.append(seconds)
            clock['t'] += seconds

        opener = Opener({'a.example/x': ('ok', 'text/plain'), 'b.example/x': ('ok', 'text/plain')})
        client = common.Http(min_interval=1.0, opener=opener, sleep=sleep, clock=lambda: clock['t'])
        client.get('https://a.example/x')
        client.get('https://b.example/x')
        client.get('https://a.example/x')
        self.assertEqual(slept, [1.0], 'only the second request to the same host waits')

    def test_oversized_answer_is_an_error(self):
        client = http(Opener({'a.example/x': ('x' * 11, 'text/plain')}))
        with mock.patch.object(common, 'MAX_BYTES', 10):
            with self.assertRaises(common.FetchError) as caught:
                client.get('https://a.example/x')
            self.assertEqual(caught.exception.code, 'too_large')
        with mock.patch.object(common, 'MAX_BYTES', 11):
            self.assertEqual(client.get('https://a.example/x')[1], b'x' * 11)

    def test_retry_then_success_and_no_retry_on_404(self):
        attempts = []

        def flaky(_):
            attempts.append(1)
            if len(attempts) < 3:
                return urllib.error.HTTPError('https://a.example/x', 503, 'busy', {}, None)
            return 'ok', 'text/plain'

        slept = []
        client = common.Http(min_interval=0, backoff=(2, 6), opener=Opener({'a.example/x': flaky}), sleep=slept.append)
        self.assertEqual(client.get_text('https://a.example/x'), 'ok')
        self.assertEqual(slept, [2, 6])
        missing = Opener({'a.example/x': urllib.error.HTTPError('https://a.example/x', 404, 'no', {}, None)})
        with self.assertRaises(common.FetchError) as caught:
            http(missing).get('https://a.example/x')
        self.assertEqual((caught.exception.code, len(missing.calls)), ('http_404', 1))

    def test_html_where_json_expected(self):
        client = http(Opener({'a.example/api': ('<html><body>점검 중</body></html>', 'text/html')}))
        with self.assertRaises(common.FetchError) as caught:
            client.get_json('https://a.example/api')
        self.assertEqual(caught.exception.code, 'html_instead_of_json')


class RedactionTest(unittest.TestCase):
    def test_redact(self):
        text = f'https://x.example/y?serviceKey={SECRET}&page=1 crtfcKey=abc apiKeyNm=zz'
        self.assertEqual(common.redact(text), 'https://x.example/y?serviceKey=***&page=1 crtfcKey=*** apiKeyNm=***')
        encoded = 'SeCrEt%2FKey%2B1%3D%3D'
        self.assertNotIn(SECRET, common.redact(f'near {SECRET} and {encoded}', (SECRET,)))
        self.assertNotIn(encoded, common.redact(f'near {SECRET} and {encoded}', (SECRET,)))

    def test_redact_encoded_and_json_forms(self):
        nested = 'next=https%3A%2F%2Fa.example%2Fy%3FserviceKey%3DAbC%252Fd%253D%26page%3D2'
        self.assertEqual(common.redact(nested), 'next=https%3A%2F%2Fa.example%2Fy%3FserviceKey%3D***%26page%3D2')
        body = '{"apiKeyNm":"a\\/b+c==","crtfcKey" : "x\\"y","other":"keep"}'
        self.assertEqual(common.redact(body), '{"apiKeyNm":"***","crtfcKey" : "***","other":"keep"}')

    def test_errors_never_carry_the_key(self):
        def fail(_):
            return urllib.error.HTTPError(f'https://{KAPI}?serviceKey={SECRET}', 500, f'bad key {SECRET}', {}, None)

        client = http(Opener({KAPI: fail}))
        with self.assertRaises(common.FetchError) as caught:
            client.get_json(f'https://{KAPI}', {'serviceKey': SECRET}, secrets=(SECRET,))
        error = caught.exception
        self.assertNotIn(SECRET, str(error))
        self.assertNotIn('Key', str(error))
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__, 'the original exception (full URL) is not shown')
        with tempfile.TemporaryDirectory() as tmp:
            collect(tmp, client, {'data_go_kr': SECRET}, NOW, adapters=(kstartup_api,))
            written = ''.join(path.read_text(encoding='utf-8') for path in Path(tmp).iterdir() if path.is_file())
            self.assertIn('http_500', written)
            for form in (SECRET, 'SeCrEt%2FKey', 'SeCrEt'):
                self.assertNotIn(form, written)


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / 'benefits'

    def tearDown(self):
        self.tmp.cleanup()

    def run_collect(self, routes, adapters=(kstartup_rss, bizinfo_list), keys=None, now=NOW):
        opener = Opener(routes)
        summary = collect(self.base, http(opener), keys or {}, now, adapters=adapters)
        return summary, opener

    def items(self):
        return common.load_items(self.base)

    def test_collect_twice_adds_nothing(self):
        first, _ = self.run_collect(keyless_routes())
        self.assertEqual([entry['new'] for entry in first], [5, 5])
        before = self.items()
        second, opener = self.run_collect(keyless_routes(), now=NOW + timedelta(hours=1))
        self.assertEqual([entry['new'] for entry in second], [0, 0])
        after = self.items()
        self.assertEqual(sorted(after), sorted(before))
        strip = lambda store: {key: {k: v for k, v in value.items() if k not in ('fetched_at', 'seen_at')}  # noqa: E731
                               for key, value in store.items()}
        self.assertEqual(strip(after), strip(before))
        self.assertEqual(sum(LIST in url for url in opener.calls), 1, 'a page with nothing new stops the list')

    def test_files_are_private(self):
        self.run_collect(keyless_routes())
        self.assertEqual(stat.S_IMODE(os.stat(self.base).st_mode), 0o700)
        for name in ('items.json', 'state.json'):
            self.assertEqual(stat.S_IMODE(os.stat(self.base / name).st_mode), 0o600)

    def test_list_stops_on_repeated_page_and_at_the_cap(self):
        same = lambda query: (fixture('benefits_bizinfo_list.html', 'r'), 'text/html')  # noqa: E731
        _, opener = self.run_collect({LIST: same}, adapters=(bizinfo_list,))
        self.assertEqual(len(opener.calls), 2, 'a page that repeats the previous one is not new')

        def distinct(query):
            page = int(query['cpage'][0])
            text = fixture('benefits_bizinfo_list.html', 'r')
            return text.replace('PBLN_000000000128', f'PBLN_00000000{page:03d}'), 'text/html'

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bizinfo_list, 'MAX_PAGES', 3):
            opener = Opener({LIST: distinct})
            collect(tmp, http(opener), {}, NOW, adapters=(bizinfo_list,))
            self.assertEqual(len(opener.calls), 3)

    def test_failing_source_keeps_its_items(self):
        self.run_collect(keyless_routes())
        broken = keyless_routes(rss=urllib.error.HTTPError('https://' + RSS, 503, 'down', {}, None))
        summary, _ = self.run_collect(broken, now=NOW + timedelta(hours=1))
        self.assertEqual(summary[0], {'source': 'kstartup_rss', 'status': 'error', 'code': 'http_503'})
        self.assertEqual(len([key for key in self.items() if key.startswith('kstartup-')]), 5)
        state = common.load_state(self.base)['sources']['kstartup_rss']
        self.assertEqual(state['last_success'], common.stamp(NOW))
        self.assertEqual(state['error']['code'], 'http_503')

    def test_empty_and_html_results_are_errors(self):
        empty = keyless_routes(rss=('<?xml version="1.0"?><rss><channel></channel></rss>', 'application/rss+xml'))
        summary, _ = self.run_collect(empty, adapters=(kstartup_rss,))
        self.assertEqual(summary[0]['status'], 'error')
        login = {KAPI: ('<html><body>로그인</body></html>', 'text/html')}
        summary, _ = self.run_collect(login, adapters=(kstartup_api,), keys={'data_go_kr': 'k'})
        self.assertEqual(summary[0]['code'], 'html_instead_of_json')

    def test_missing_key_is_skipped(self):
        summary, opener = self.run_collect({}, adapters=(kstartup_api, bizinfo_api, gov24, youthcenter))
        self.assertEqual([entry['status'] for entry in summary], ['no_key'] * 4)
        self.assertEqual(opener.calls, [])

    def test_api_merges_into_the_feed_item(self):
        api = {KAPI: (fixture('benefits_kstartup_api.json'), 'application/json')}
        self.run_collect(dict(keyless_routes(), **api), adapters=(kstartup_rss, kstartup_api), keys={'data_go_kr': 'k'})
        merged = self.items()['kstartup-176224']
        self.assertEqual(merged['deadline'], '2027-01-31')
        self.assertEqual(merged['listed_by'], ['kstartup_api', 'kstartup_rss'])

    def test_feed_absence_closes_an_item(self):
        self.run_collect(keyless_routes(), adapters=(kstartup_rss,))
        shorter = fixture('benefits_kstartup.xml', 'r')
        cut = shorter.index('<item>', shorter.index('id=179853') - 200)
        shorter = shorter[:cut] + '</channel></rss>'
        self.run_collect(keyless_routes(rss=(shorter, 'application/rss+xml')), adapters=(kstartup_rss,))
        self.assertTrue(self.items()['kstartup-179853'].get('closed_at'))
        self.assertFalse(self.items()['kstartup-173424'].get('closed_at'))

    def test_list_keeps_expired_items_it_still_shows(self):
        old, late = 'bizinfo-PBLN_000000000000001', 'bizinfo-PBLN_000000000000002'
        self.run_collect({LIST: pages(listing((1, '2026-11-01 ~ 2026-11-10'), (2, '2026-12-01 ~ 2026-12-20')))},
                         adapters=(bizinfo_list,))
        self.assertEqual(sorted(self.items()), [old, late], 'still on the list: not pruned')
        result = match.evaluate(self.items()[late], {}, NOW.date())
        self.assertEqual(result['verdict'], match.CHECK)
        self.assertIn('목록에 아직 있음, 마감 연장 확인', result['checks'])
        self.run_collect({LIST: pages(listing((3, '2026-12-20 ~ 2027-01-20')))}, adapters=(bizinfo_list,),
                         now=NOW + timedelta(hours=1))
        self.assertNotIn(old, self.items(), 'off the list and past the keep window')
        self.assertEqual(match.evaluate(self.items()[late], {}, NOW.date()), {'dropped': 'expired'})

    def test_pruned_rows_are_not_new_again(self):
        self.run_collect({LIST: pages(listing((1, '2026-11-01 ~ 2026-11-10')))}, adapters=(bizinfo_list,))
        self.run_collect({LIST: pages(listing((3, '2026-12-20 ~ 2027-01-20')))}, adapters=(bizinfo_list,),
                         now=NOW + timedelta(hours=1))
        self.assertNotIn('bizinfo-PBLN_000000000000001', self.items())
        later = pages(listing((4, '2026-12-22 ~ 2027-01-22'), (3, '2026-12-20 ~ 2027-01-20')),
                      listing((1, '2026-11-01 ~ 2026-11-10')), listing((5, '2026-11-01 ~ 2027-01-05')))
        summary, opener = self.run_collect({LIST: later}, adapters=(bizinfo_list,), now=NOW + timedelta(hours=2))
        self.assertEqual(summary[0]['new'], 1)
        self.assertEqual(len(opener.calls), 2, 'a page of known and pruned rows stops the list')

    def test_gov24_reads_every_page_and_a_cut_list_is_an_error(self):
        host = 'api.odcloud.kr/api/gov24/v3/'
        services = [{'서비스ID': str(n), '서비스명': f'서비스 {n}', '신청기한': '상시신청'} for n in range(5)]
        flags = [{'서비스ID': str(n), 'JA0110': 19, 'JA0111': 34} for n in range(6)]

        def serve(rows, total=None):
            def route(query):
                page, size = int(query['page'][0]), int(query['perPage'][0])
                return json.dumps({'totalCount': total or len(rows), 'data': rows[(page - 1) * size:page * size]}), \
                    'application/json'
            return route

        run = lambda listed, hour, total=None: self.run_collect(  # noqa: E731
            {host + 'serviceList': serve(listed, total), host + 'supportConditions': serve(flags)}, adapters=(gov24,),
            keys={'data_go_kr': 'k'}, now=NOW + timedelta(hours=hour))
        with mock.patch.object(gov24, 'PER_PAGE', 2):
            summary, opener = run(services, 0)
            self.assertEqual((summary[0]['status'], len(opener.calls)), ('ok', 6))
            self.assertEqual(len(self.items()), 5, 'conditions of an unlisted service make no item')
            self.assertEqual(self.items()['gov24-4']['conditions']['age_max'], 34, 'the last page is read in the same run')
            summary, _ = run(services[:3], 1, total=5)
            self.assertEqual((summary[0]['status'], summary[0]['code']), ('error', 'ValueError'))
            self.assertFalse(any(record.get('closed_at') for record in self.items().values()), 'a cut list closes nothing')
            summary, _ = run(services[:4], 2)
        self.assertEqual(summary[0]['closed'], 1)
        self.assertTrue(self.items()['gov24-4']['closed_at'])

    def test_a_much_shorter_feed_closes_nothing(self):
        self.run_collect(keyless_routes(), adapters=(kstartup_rss,))
        feed = fixture('benefits_kstartup.xml', 'r')
        cut = feed.index('<item>', feed.index('<item>', feed.index('<item>') + 1) + 1)
        summary, _ = self.run_collect(keyless_routes(rss=(feed[:cut] + '</channel></rss>', 'application/rss+xml')),
                                      adapters=(kstartup_rss,), now=NOW + timedelta(hours=1))
        self.assertEqual((summary[0]['count'], summary[0]['closed']), (2, 0), 'under half the last count: a partial feed')
        self.assertFalse(any(record.get('closed_at') for record in self.items().values()))

    def test_youthcenter_reads_every_page_and_closes_ended_policies(self):
        rows = youthcenter_rows()
        pages_seen = []

        def route(query):
            page = int(query['pageNum'][0])
            pages_seen.append(page)
            chunk = rows[(page - 1) * 3:page * 3]
            return json.dumps({'resultCode': 200, 'result': {'pagging': {'totCount': len(rows)},
                                                               'youthPolicyList': chunk}}), 'application/json'

        with mock.patch.object(youthcenter, 'PER_PAGE', 3):
            summary, _ = self.run_collect({YC: route}, adapters=(youthcenter,), keys={'youthcenter': SECRET})
            self.assertEqual(pages_seen, [1, 2, 3])
            self.assertEqual((summary[0]['status'], summary[0]['count']), ('ok', 6), 'the 마감 policy is left out')
            for name in ('items.json', 'state.json'):
                self.assertNotIn(SECRET, (self.base / name).read_text(encoding='utf-8'))
            rows[1]['aplyPrdSeCd'] = '0057003'
            summary, _ = self.run_collect({YC: route}, adapters=(youthcenter,), keys={'youthcenter': SECRET},
                                          now=NOW + timedelta(hours=1))
        self.assertEqual(summary[0]['closed'], 1, 'a policy whose application ended closes')
        self.assertTrue(self.items()['youthcenter-P2']['closed_at'])

if __name__ == '__main__':
    unittest.main()
