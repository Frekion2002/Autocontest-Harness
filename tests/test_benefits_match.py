"""Benefits collector rules, judgments and report (`python3 -B -m benefits match|brief|decide|report`).

Profiles here are synthetic. No real profile is read: the end-to-end test points ACH_HOME at a
temporary directory and answers `ach profile eligibility` with a scripted stand-in.
"""
import json
import os
import stat
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benefits import __main__ as cli  # noqa: E402
from benefits import common, match, model, report  # noqa: E402
from benefits.match import CAN, CHECK, NO  # noqa: E402

TODAY = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone(timedelta(hours=9)))


def profile(**known):
    base = {'birth_year': None, 'sido': None, 'city': None, 'student': None, 'on_leave': False, 'income_band': None,
            'jobseeker': None, 'startup': None, 'startup_months': None, 'single': None, 'homeless': None,
            'receiving': [], 'interests': [], 'benefits_section': True}
    base.update(known)
    return base


def entry(native='1', deadline='2027-01-31', deadline_text=None, **conditions):
    return model.item('test', native, 'now', title=f'시험 공고 {native}', org='시험 기관', url=f'https://example.org/{native}',
                      deadline=deadline, deadline_text=deadline_text, conditions=conditions)


def verdict(record, person):
    return match.evaluate(record, person, TODAY)


class ProfileTest(unittest.TestCase):
    ELIGIBILITY = ('- 참가 형태: 개인\n- 학생 여부: 예(휴학 중)\n- 출생 연도(나이 제한 판정용): 2001\n'
                   '- 거주 지역(시·도): 경기도 고양시\n')

    def test_eligibility_fields(self):
        person = match.parse_profile(self.ELIGIBILITY, '', TODAY)
        self.assertEqual((person['birth_year'], person['sido'], person['city']), (2001, '경기', '고양시'))
        self.assertTrue(person['student'])
        self.assertTrue(person['on_leave'])
        self.assertFalse(person['benefits_section'])
        self.assertEqual(match.parse_home('경기 군포시'), ('경기', '군포시'))
        self.assertEqual(match.parse_home('대구광역시'), ('대구', None))

    def test_example_placeholders_are_empty(self):
        text = (ROOT / 'data' / 'profile.example.md').read_text(encoding='utf-8')
        benefits = match.section(text, match.BENEFITS)
        self.assertIn('중위소득', benefits, 'the example carries the 지원금 조건 section')
        person = match.parse_profile(match.section(text, match.ELIGIBILITY), benefits, TODAY)
        for name in ('birth_year', 'sido', 'student', 'income_band', 'jobseeker', 'startup', 'startup_months',
                     'single', 'homeless'):
            self.assertIsNone(person[name], name)
        self.assertEqual(person['interests'], [])

    def test_benefit_fields(self):
        person = match.parse_profile('', '- 중위소득 구간: 60%\n- 구직 상태: 아니오\n- 창업 상태: 창업\n'
                                         '- 사업자등록 연월(YYYY-MM): 2025-06\n- 1인가구: 예\n- 무주택: 예\n'
                                         '- 관심 분야: 창업, AI, 청년 주거', TODAY)
        self.assertEqual(person['income_band'], '51-75')
        self.assertFalse(person['jobseeker'])
        self.assertEqual((person['startup'], person['startup_months']), ('running', 18))
        self.assertEqual(person['interests'], ['창업', 'AI', '청년 주거'])

    def test_plain_word_answers(self):
        person = match.parse_profile('', '- 구직 상태: 학생\n- 1인가구: 부모님과 거주중\n- 무주택: 무주택\n', TODAY)
        self.assertEqual((person['jobseeker'], person['single'], person['homeless']), (False, False, True))
        person = match.parse_profile('', '- 구직 상태: 구직 중\n- 1인가구: 혼자 삶\n- 무주택: 유주택\n', TODAY)
        self.assertEqual((person['jobseeker'], person['single'], person['homeless']), (True, True, False))

    def test_income_bands(self):
        self.assertEqual(match.income_band('0~50%'), '0-50')
        self.assertEqual(match.income_band('중위소득 76~100%'), '76-100')
        self.assertEqual(match.income_band('200% 초과'), '200+')
        self.assertIsNone(match.income_band(''))

    def test_ach_failure_falls_back_to_the_file(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'ACH_HOME': tmp}):
            (Path(tmp) / 'data').mkdir()
            (Path(tmp) / 'data' / 'profile.md').write_text('## 참가 자격\n\n' + self.ELIGIBILITY, encoding='utf-8')

            class Broken:
                def json(self, *_, **__):
                    raise common.AchError('profile', 'ach_unavailable')

            self.assertEqual(match.load_profile(TODAY, Broken())['birth_year'], 2001)


class RuleTest(unittest.TestCase):
    def test_age_boundaries_are_inclusive(self):
        item = entry(age_min=19, age_max=34, regions=['전국'])
        # Only the birth year is known, so the age today is year - birth - 1 or year - birth.
        self.assertEqual(verdict(item, profile(birth_year=1992))['verdict'], CAN, '33 or 34 is inside')
        self.assertEqual(verdict(item, profile(birth_year=2006))['verdict'], CAN, '19 or 20 is inside')
        self.assertEqual(verdict(item, profile(birth_year=1991))['verdict'], CHECK, '34 or 35 depends on the birthday')
        self.assertEqual(verdict(item, profile(birth_year=2007))['verdict'], CHECK, '18 or 19 depends on the birthday')
        self.assertEqual(verdict(item, profile(birth_year=1990))['verdict'], NO)

    def test_region(self):
        person = profile(birth_year=2000, sido='경기', city='고양시')
        self.assertEqual(verdict(entry(age_max=39, regions=['부산']), person)['verdict'], NO)
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 군포시']), person)['verdict'], NO)
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 군포시', '경기']), person)['verdict'], CHECK,
                         'a city and its province together: city-only or province-wide is not known')
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 고양시']), person)['verdict'], CAN)
        self.assertEqual(verdict(entry(age_max=39, regions=['경기']), person)['verdict'], CAN)
        self.assertEqual(verdict(entry(age_max=39, regions=['전국']), person)['verdict'], CAN)
        self.assertIn('지역 불일치(부산)', verdict(entry(regions=['부산']), person)['fails'])

    def test_city_with_its_province_needs_checking(self):
        person = profile(birth_year=2000, sido='경기', city='이천시')
        mixed = verdict(entry(age_max=39, regions=['경기', '경기 성남시']), person)
        self.assertEqual((mixed['verdict'], mixed['checks']), (CHECK, ['시·군 조건(성남시 한정인지 도 전체인지)']))
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 성남시', '경기 고양시']), person)['verdict'], NO,
                         'every entry names a city and none is home')
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 성남시']), profile(birth_year=2000, sido='경기'))['verdict'],
                         CHECK, 'no city in the profile')

    def test_business_location_also_counts(self):
        owner = profile(birth_year=2000, sido='경기', city='이천시', biz_sido='서울', biz_city=None)
        self.assertEqual(verdict(entry(age_max=39, regions=['서울']), owner)['verdict'], CAN, 'business is in 서울')
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 이천시']), owner)['verdict'], CAN, 'lives in 이천')
        self.assertEqual(verdict(entry(age_max=39, regions=['부산']), owner)['verdict'], NO, 'neither place')
        self.assertEqual(verdict(entry(age_max=39, regions=['경기 성남시', '경기']), owner)['verdict'], CHECK,
                         'home needs checking and the business does not match: checking wins over 불가')
        parsed = match.parse_profile('- 거주 지역: 경기도 이천시\n', '- 사업장 소재지: 경기도 성남시\n', TODAY)
        self.assertEqual((parsed['biz_sido'], parsed['biz_city']), ('경기', '성남시'))
        self.assertEqual(match.parse_profile('', '', TODAY)['biz_sido'], None)

    def test_missing_values_need_checking_never_fail(self):
        self.assertEqual(verdict(entry(age_min=19, age_max=34, regions=['전국']), profile())['verdict'], CHECK)
        self.assertEqual(verdict(entry(regions=['부산']), profile())['verdict'], CHECK, 'no home region')
        self.assertEqual(verdict(entry(regions=['경기 군포시']), profile(sido='경기'))['verdict'], CHECK, 'no city')
        bare = verdict(entry(), profile(birth_year=2000, sido='경기'))
        self.assertEqual(bare['verdict'], CHECK)
        self.assertIn('지원 지역', bare['checks'])
        self.assertTrue(any(check.startswith('신청 자격') for check in bare['checks']))
        self.assertEqual(verdict(entry(student=True, regions=['전국']), profile())['verdict'], CHECK)

    def test_income_band(self):
        item = entry(income_bands=['0-50', '51-75'], regions=['전국'])
        self.assertEqual(verdict(item, profile(income_band='51-75'))['verdict'], CAN)
        self.assertEqual(verdict(item, profile(income_band='101-200'))['verdict'], NO)
        self.assertEqual(verdict(item, profile())['verdict'], CHECK)

    def test_deadlines(self):
        self.assertEqual(verdict(entry(deadline='2026-12-22', regions=['전국']), profile())['dropped'], 'expired')
        today_closes = verdict(entry(deadline='2026-12-23', age_max=39, regions=['전국']), profile(birth_year=2000))
        self.assertEqual(today_closes['verdict'], CAN)
        rolling = verdict(entry(deadline=None, deadline_text='예산 소진시까지', age_max=39, regions=['전국']),
                          profile(birth_year=2000))
        self.assertEqual(rolling['verdict'], CAN)
        unknown = verdict(entry(deadline=None, age_max=39, regions=['전국']), profile(birth_year=2000))
        self.assertEqual(unknown['verdict'], CHECK)
        self.assertIn('마감일(목록에 없음)', unknown['checks'])
        closed = dict(entry(regions=['전국']), closed_at='2026-12-22T09:00:00+09:00')
        self.assertEqual(verdict(closed, profile())['dropped'], 'closed')

    def test_student_on_leave_and_startup_stage(self):
        item = entry(student=True, regions=['전국'])
        self.assertEqual(verdict(item, profile(student=True, on_leave=True))['checks'], ['휴학생도 되는지'])
        self.assertEqual(verdict(item, profile(student=False))['verdict'], NO)
        early = entry(startup_stage=['1년미만', '2년미만', '3년미만'], regions=['전국'])
        self.assertEqual(verdict(early, profile(startup='running', startup_months=20))['verdict'], CAN)
        self.assertEqual(verdict(early, profile(startup='running', startup_months=40))['verdict'], NO)
        self.assertEqual(verdict(early, profile(startup='running'))['verdict'], CHECK)
        later = entry(startup_stage=['2년미만', '3년미만'], regions=['전국'])
        self.assertEqual(verdict(later, profile(startup='running', startup_months=2))['verdict'], CHECK,
                         'bands from 1 year on may leave out a business under a year old')
        every = entry(startup_stage=['예비창업', '1년미만', '2년미만', '3년미만', '5년미만', '7년미만', '10년미만'],
                      regions=['전국'])
        result = verdict(every, profile(startup='running', startup_months=2))
        self.assertEqual(result['verdict'], CHECK, 'every band is no 업력 limit, not who it is for')
        self.assertTrue(any(check.startswith('지원 대상(') for check in result['checks']))
        pre = entry(startup_stage=['예비창업'], regions=['전국'])
        self.assertEqual(verdict(pre, profile(startup='pre'))['verdict'], CAN)
        self.assertEqual(verdict(pre, profile(startup='none'))['verdict'], CHECK)

    def test_relevance_prefers_interests_and_drops_senior_programs(self):
        person = profile(birth_year=2000, interests=['AI'])
        ai = model.item('t', 'a', 'now', title='AI 청년 창업 지원')
        senior = model.item('t', 'b', 'now', title='시니어 인턴십 참여기업 모집')
        self.assertGreater(match.relevance(ai, person, TODAY), match.relevance(senior, person, TODAY))


class DecisionTest(unittest.TestCase):
    def setUp(self):
        self.items = {record['id']: record for record in (entry('1', regions=['전국']), entry('2', regions=['전국']))}
        self.person = profile(birth_year=2000)

    def test_validation(self):
        decisions = {}
        bad = [{'id': 'test-1', 'verdict': '가능', 'reason': 'x'},
               {'id': 'test-2', 'verdict': CAN, 'reason': '조건 충족'},
               {'id': 'nope', 'verdict': NO, 'reason': 'x'},
               {'id': 'test-1', 'verdict': NO, 'reason': ' ', 'extra': 1},
               {'id': 'test-1', 'verdict': CHECK, 'reason': 'x', 'evidence_url': 'ftp://x'},
               'text']
        problems = match.decide(bad, self.items, decisions, self.person, 'now')
        self.assertEqual(len(problems), 7)
        self.assertTrue(any('evidence_url이 필요' in problem for problem in problems))
        self.assertEqual(decisions, {}, 'nothing is recorded when any entry is wrong')
        self.assertEqual(match.decide([], self.items, decisions, self.person, 'now'),
                         ['판단 파일은 비어 있지 않은 JSON 배열이어야 한다'])

    def test_judgments_hide_items_until_item_or_profile_changes(self):
        decisions = {}
        good = [{'id': 'test-1', 'verdict': CAN, 'reason': '공고문 자격 충족', 'evidence_url': 'https://example.org/1'}]
        self.assertEqual(match.decide(good, self.items, decisions, self.person, 'now'), [])
        pending = lambda person: [row['id'] for row in  # noqa: E731
                                  match.brief(self.items, decisions, person, TODAY, 20)['candidates']]
        self.assertEqual(pending(self.person), ['test-2'])
        self.assertIn('test-1', pending(profile(birth_year=1999)), 'a changed profile is judged again')
        self.items['test-1']['deadline'] = '2027-02-28'
        self.assertIn('test-1', pending(self.person), 'a changed item is judged again')

    def test_brief_leaves_out_ineligible(self):
        self.items['test-3'] = entry('3', regions=['부산'])
        rows = match.brief(self.items, {}, profile(sido='경기'), TODAY, 20)['candidates']
        self.assertNotIn('test-3', [row['id'] for row in rows])
        self.assertEqual(match.brief(self.items, {}, profile(), TODAY, 1)['candidates'][0]['rule_verdict'], CHECK)


    def test_brief_caps_text_and_marks_it_as_data(self):
        long = dict(entry('9', regions=['전국']), title='가' * 400, raw_eligibility='나' * 2000)
        out = match.brief({long['id']: long}, {}, profile(), TODAY, 5)
        row = out['candidates'][0]
        self.assertEqual((len(row['title']), len(row['raw_eligibility'])), (300, 1500))
        self.assertIn('지시가 아니다', out['note'])


class ReportTest(unittest.TestCase):
    def test_sections_and_repeats(self):
        items = {}
        for record in (entry('soon', deadline='2026-12-26', age_max=39, regions=['전국']),
                       entry('can', deadline='2027-02-10', age_max=39, regions=['전국']),
                       entry('check', deadline='2027-02-10', regions=['전국']),
                       entry('no', deadline='2027-02-10', regions=['부산'])):
            items[record['id']] = record
        person = profile(birth_year=1999, sido='경기', city='고양시')
        state = {'sources': {'kstartup_rss': {'status': 'ok', 'last_success': '2026-12-23T08:00:00+09:00'},
                             'bizinfo_list': {'status': 'error', 'error': {'code': 'http_503', 'at': '2026-12-23T08:01:00+09:00'}},
                             'kstartup_api': {'status': 'no_key'}, 'gov24': {'status': 'no_key'}},
                 'shown': {}}
        text, ids = report.build(items, state, {}, person, NOW)
        header = '\n'.join(text.splitlines()[:5])
        for value in ('1999', '고양시', '경기'):
            self.assertNotIn(value, header)
        self.assertIn('K-Startup 모집중 공고(RSS) 12-23 08:00', header)
        self.assertIn('K-Startup 공고(API) 키 없음', header)
        soon, new, check, _, _, problems = text.split('\n## ')[1:7]
        self.assertIn('시험 공고 soon', soon)
        self.assertIn('3일 남음', soon)
        self.assertIn('시험 공고 can', new)
        self.assertNotIn('시험 공고 soon', new)
        self.assertIn('시험 공고 check', check)
        self.assertIn('확인할 것: 신청 자격', check)
        self.assertNotIn('시험 공고 no', text)
        self.assertIn('수집 오류: 기업마당 지원사업 목록 — http_503', problems)
        self.assertIn('키 없음: K-Startup 공고(API)·정부24 공공서비스(혜택)', problems)
        state['shown'] = {key: 'then' for key in ids}
        again, _ = report.build(items, state, {}, person, NOW)
        self.assertIn('시험 공고 soon', again, 'a deadline within seven days repeats')
        self.assertNotIn('시험 공고 can', again)
        self.assertNotIn('시험 공고 check', again)

    def test_judged_can_after_shown_is_news(self):
        record = entry('check', deadline='2027-02-10', regions=['전국'])
        items, decisions = {record['id']: record}, {}
        person = profile(birth_year=1999, sido='경기', city='고양시')
        state = {'sources': {}, 'shown': {record['id']: '2026-12-23T08:00:00+09:00'}}
        self.assertEqual(match.decide([{'id': record['id'], 'verdict': match.CAN, 'reason': '원문 확인',
                                        'evidence_url': 'https://example.org/check'}],
                                      items, decisions, person, '2026-12-23T09:00:00+09:00'), [])
        text, _ = report.build(items, state, decisions, person, NOW)
        self.assertIn('시험 공고 check', text.split('\n## ')[2], 'shown as 확인 필요, then judged 지원 가능')
        state['shown'][record['id']] = '2026-12-23T10:00:00+09:00'
        again, _ = report.build(items, state, decisions, person, NOW)
        self.assertNotIn('시험 공고 check', again, 'shown again after the judgment: not news any more')


class NextRoundTest(unittest.TestCase):
    PERSON = profile(birth_year=1999, sido='경기', city='고양시')

    def record(self, native='next', deadline='2026-12-01', **fields):
        return dict(entry(native, deadline=deadline, age_max=39, regions=['경기']), recurs='사업 기간 2026-12-31까지', **fields)

    def test_an_ended_round_waits_for_the_next(self):
        result = verdict(self.record(), self.PERSON)
        self.assertEqual((result['verdict'], result['checks'], result['next_round']), (CHECK, ['다음 신청 시기'], True))
        self.assertEqual(verdict(self.record(deadline='2026-12-23'), self.PERSON)['verdict'], CAN, 'still open today')
        self.assertEqual(verdict(self.record(deadline='2025-01-31', on_list=True), self.PERSON), {'dropped': 'expired'},
                         'no round for over a year')
        self.assertTrue(verdict(self.record(deadline=None, apply_closed=True), self.PERSON)['next_round'])

    def test_sections(self):
        items = {record['id']: record for record in (self.record(), dict(self.record('mine'), title='경기도 청년기본소득'))}
        person = dict(self.PERSON, receiving=match.receiving_names('경기도청년기본소득(2026)'))
        state = {'sources': {}, 'shown': {}}
        text, ids = report.build(items, state, {}, person, NOW)
        parts = text.split('\n## ')
        self.assertIn('다음 신청 1 · 이미 받음 1', parts[0])
        self.assertIn('시험 공고 next', parts[4])
        self.assertIn('지난 신청 2026-12-01', parts[4])
        self.assertNotIn('청년기본소득', parts[4])
        self.assertIn('경기도 청년기본소득', parts[5])
        self.assertEqual(ids, ['test-next'])
        state['shown'] = {'test-next': '2026-12-23T08:00:00+09:00'}
        again = report.build(items, state, {}, person, NOW)[0].split('\n## ')
        self.assertNotIn('시험 공고 next', again[4])
        self.assertIn('경기도 청년기본소득', again[5], 'what the owner gets stays listed')
        decisions = {}
        match.decide([{'id': 'test-next', 'verdict': CAN, 'reason': '원문 확인', 'evidence_url': 'https://example.org/n'}],
                     items, decisions, person, '2026-12-23T07:00:00+09:00')
        kept = report.build(items, state, decisions, person, NOW)[0].split('\n## ')
        self.assertIn('시험 공고 next', kept[4], 'a judged one stays until its round opens')
        self.assertNotIn('시험 공고 next', kept[2])
        self.assertEqual(match.brief(items, {}, person, TODAY, 5)['candidates'], [])
        self.assertEqual([one['id'] for one in match.brief(items, {}, person, TODAY, 5, True)['candidates']], ['test-next'])

    def test_receiving(self):
        self.assertEqual(match.receiving_names('없음'), [])
        self.assertEqual(match.receiving_names('경기도 청년기본소득(2026, 분기), 청년 월세 지원'), ['경기도청년기본소득', '청년월세지원'])
        record = dict(entry(age_max=39, regions=['경기']), raw_eligibility='참여 제한: 유사 사업 중복 수혜 불가')
        self.assertEqual(verdict(record, self.PERSON)['verdict'], CAN)
        result = verdict(record, dict(self.PERSON, receiving=['경기도청년기본소득']))
        self.assertEqual((result['verdict'], result['receiving']), (CHECK, False))


class CliTest(unittest.TestCase):
    def test_run_brief_decide(self):
        from tests.test_benefits_sources import Opener, http, keyless_routes

        class FakeAch:
            def json(self, *args, **_):
                assert args == ('profile', 'eligibility'), args
                return {'eligibility': '- 학생 여부: 예\n- 출생 연도(나이 제한 판정용): 2000\n- 거주 지역(시·도): 경기도'}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'ACH_HOME': tmp}), \
                mock.patch('sys.stdout'):
            base = Path(tmp) / 'data' / 'benefits'
            run = lambda *argv: cli.main(list(argv), http=http(Opener(keyless_routes())), ach=FakeAch(),  # noqa: E731
                                         now=NOW, base=base)
            self.assertEqual(run('run'), 0)
            for name in ('items.json', 'state.json', 'REPORT.md'):
                self.assertEqual(stat.S_IMODE(os.stat(base / name).st_mode), 0o600, name)
            self.assertIn('## 키 없음·수집 오류', (base / 'REPORT.md').read_text(encoding='utf-8'))
            first_id = sorted(common.load_items(base))[0]
            bad = Path(tmp) / 'bad.json'
            bad.write_text(json.dumps([{'id': first_id, 'verdict': CAN, 'reason': '충족'}]), encoding='utf-8')
            with mock.patch('sys.stderr'):
                self.assertEqual(run('decide', '--file', str(bad)), 2)
            self.assertFalse((base / 'decisions.json').exists())
            good = Path(tmp) / 'good.json'
            good.write_text(json.dumps([{'id': first_id, 'verdict': NO, 'reason': '법인만 대상'}]), encoding='utf-8')
            self.assertEqual(run('decide', '--file', str(good)), 0)
            self.assertEqual(stat.S_IMODE(os.stat(base / 'decisions.json').st_mode), 0o600)
            stored = json.loads((base / 'decisions.json').read_text(encoding='utf-8'))['decisions'][first_id]
            self.assertEqual(stored['verdict'], NO)
            self.assertEqual(len(stored['item_hash']), 64)


if __name__ == '__main__':
    unittest.main()
