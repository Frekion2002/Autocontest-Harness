"""`data/benefits/REPORT.md`: the Korean digest.

Sections: 이번 주 마감(7일 이내) / 새로 나온 지원 가능(최대 10) / 확인 필요 / 다음 신청 때 받을 수
있는 것 / 이미 받는 지원 / 키 없음·수집 오류. An item appears once in the new, to-check and
next-round sections; after that it comes back only when its deadline is within seven days. A
next-round item the session judged 지원 가능, and what the owner already gets, stay listed. The header names sources and counts, never profile values.
"""
from datetime import date, timedelta

from .common import parse_time_kst
from .match import CAN, CHECK, NO, assess, rank
from .model import is_rolling
from .sources import ADAPTERS

WEEK = 7
NEW_LIMIT = 10
CHECK_LIMIT = 15
NEXT_LIMIT = 15
SOON_LIMIT = 20
LABELS = {adapter.NAME: adapter.LABEL for adapter in ADAPTERS}
KEYS = {adapter.NAME: adapter.KEY for adapter in ADAPTERS}


def when(value):
    moment = parse_time_kst(value)
    return moment.strftime('%m-%d %H:%M') if moment else '?'


def receive(record):
    summary = record.get('summary') or ''
    if summary:
        return summary if len(summary) <= 90 else summary[:90].rstrip() + '…'
    if record.get('category'):
        return f'분야 {record["category"]}(내용은 공고문)'
    return '공고문 참고'


def deadline_line(record, today, next_round=False):
    if next_round:
        last = ' ~ '.join(filter(None, (record.get('opens_at'), record.get('deadline')))) or record.get('deadline_text')
        return f'지난 신청 {last or "기간 모름"}, 다음 신청 시기는 공고 확인({record["recurs"]})'
    if record.get('deadline'):
        left = (date.fromisoformat(record['deadline']) - today).days
        return f'{record["deadline"]} ({"오늘 마감" if left == 0 else f"{left}일 남음" if left > 0 else "지남"})'
    text = record.get('deadline_text')
    if text:
        return text if is_rolling(text) else f'{text} (날짜 확인 필요)'
    return '목록에 없음(공고문 확인)'


def block(entry, today):
    record, rule, decision = entry['item'], entry['rule'], entry['decision']
    lines = [f'- **{record["title"]}** — {record.get("org") or "기관 미상"}',
             f'  - 받는 것: {receive(record)}',
             f'  - 마감: {deadline_line(record, today, rule["next_round"])}']
    if decision:
        evidence = f' ([근거]({decision["evidence_url"]}))' if decision.get('evidence_url') else ''
        lines.append(f'  - 판정: {decision["verdict"]}(세션 판단) — {decision["reason"]}{evidence}')
    else:
        lines.append(f'  - 판정: {entry["verdict"]}(규칙)')
    if rule['matched']:
        lines.append(f'  - 맞는 이유: {", ".join(rule["matched"])}')
    if entry['verdict'] == CHECK and rule['checks'] and not decision:
        lines.append(f'  - 확인할 것: {", ".join(rule["checks"])}')
    link = record.get('apply_url') or record.get('url')
    lines.append(f'  - 신청: {link}')
    if record.get('apply_url') and record.get('url') and record['url'] != record['apply_url']:
        lines.append(f'  - 공고: {record["url"]}')
    return '\n'.join(lines)


def source_line(state):
    parts = []
    for adapter in ADAPTERS:
        entry = state['sources'].get(adapter.NAME) or {}
        if entry.get('status') == 'no_key':
            parts.append(f'{adapter.LABEL} 키 없음')
        elif entry.get('last_success'):
            parts.append(f'{adapter.LABEL} {when(entry["last_success"])}')
        else:
            parts.append(f'{adapter.LABEL} 성공 기록 없음')
    return ' · '.join(parts)


def problems(state, key_warnings):
    lines, missing = [], {}
    for adapter in ADAPTERS:
        entry = state['sources'].get(adapter.NAME) or {}
        status = entry.get('status')
        if status == 'no_key':
            missing.setdefault(adapter.KEY, []).append(adapter.LABEL)
        elif status == 'error':
            error = entry.get('error') or {}
            kept = '이전 항목 유지' if entry.get('last_success') else '아직 받은 항목 없음'
            lines.append(f'- 수집 오류: {adapter.LABEL} — {error.get("code")} ({when(error.get("at"))}), {kept}')
        elif status == 'needs_check':
            lines.append(f'- {adapter.LABEL}: {entry.get("note")}')
        unknown = (entry.get('cursor') or {}).get('unknown_flag_values')
        if unknown:
            lines.append(f'- {adapter.LABEL}: 지원조건 코드 값 형식 확인 필요({", ".join(unknown)})')
    for key, labels in missing.items():
        lines.insert(0, f'- 키 없음: {"·".join(labels)} — keys.json의 `{key}`(docs/benefits_ko.md)')
    lines.extend(f'- {warning}' for warning in key_warnings)
    return lines or ['- 없음']


def build(items, state, decisions, profile, now, key_warnings=()):
    """`(markdown, ids shown in it)`."""
    today = now.date()
    entries = assess(items, decisions, profile, today)
    known = [entry for entry in entries if 'dropped' not in entry]
    receiving = sorted((entry for entry in known if entry['rule']['receiving']), key=rank)
    waiting = sorted((entry for entry in known if entry['rule']['next_round'] and not entry['rule']['receiving']
                      and entry['verdict'] != NO), key=lambda entry: (len(entry['rule']['checks']), rank(entry)))
    aside = {entry['item']['id'] for entry in receiving + waiting}
    live = [entry for entry in known if entry['item']['id'] not in aside]
    dropped = [entry['dropped'] for entry in entries if 'dropped' in entry]
    counts = {verdict: sum(1 for entry in live if entry['verdict'] == verdict) for verdict in (CAN, CHECK, NO)}
    shown = state.get('shown') or {}
    horizon = (today + timedelta(days=WEEK)).isoformat()
    candidates = sorted((entry for entry in live if entry['verdict'] != NO), key=rank)

    soon = sorted((entry for entry in candidates if entry['item'].get('deadline')
                   and today.isoformat() <= entry['item']['deadline'] <= horizon),
                  key=lambda entry: (entry['item']['deadline'], rank(entry)))
    listed = {entry['item']['id'] for entry in soon[:SOON_LIMIT]}

    def seen(entry):
        """Shown before, unless the session judged it 지원 가능 after that (then it is news)."""
        at, decision = shown.get(entry['item']['id']), entry['decision']
        return bool(at) and not (decision and decision['verdict'] == CAN and (decision.get('decided_at') or '') > at)

    fresh = [entry for entry in candidates if not seen(entry) and entry['item']['id'] not in listed]
    new_can = [entry for entry in fresh if entry['verdict'] == CAN][:NEW_LIMIT]
    to_check = [entry for entry in fresh if entry['verdict'] == CHECK]
    kept = [entry for entry in waiting if entry['verdict'] == CAN]
    to_wait = [entry for entry in waiting if entry['verdict'] != CAN and not seen(entry)]

    out = ['# 지원금·혜택 보고서', '',
           f'- 마지막 수집 성공: {source_line(state)}',
           f'- 생성 {now.strftime("%Y-%m-%d %H:%M")} · 판정 {len(known)}건: 지원 가능 {counts[CAN]} · '
           f'확인 필요 {counts[CHECK]} · 불가 {counts[NO]} · '
           f'다음 신청 {len(waiting)} · 이미 받음 {len(receiving)} (마감 지남 {dropped.count("expired")} · '
           f'모집 끝 {dropped.count("closed")} 제외)']
    if not profile.get('benefits_section'):
        out.append('- 프로필에 `## 지원금 조건` 절이 없어 소득·구직·창업·가구 조건은 확인 필요로 남는다'
                   '(data/profile.example.md 참고).')
    out += ['', f'## 이번 주 마감({WEEK}일 이내)', '']
    out += [block(entry, today) for entry in soon[:SOON_LIMIT]] or ['없음']
    if len(soon) > SOON_LIMIT:
        out.append(f'\n그 밖에 {len(soon) - SOON_LIMIT}건')
    out += ['', f'## 새로 나온 지원 가능(최대 {NEW_LIMIT})', '']
    out += [block(entry, today) for entry in new_can] or ['없음']
    out += ['', '## 확인 필요', '']
    out += [block(entry, today) for entry in to_check[:CHECK_LIMIT]] or ['없음']
    if len(to_check) > CHECK_LIMIT:
        out.append(f'\n그 밖에 {len(to_check) - CHECK_LIMIT}건은 다음 보고서에 이어서 싣는다.')
    out += ['', '## 다음 신청 때 받을 수 있는 것', '']
    out += [block(entry, today) for entry in kept + to_wait[:NEXT_LIMIT]] or ['없음']
    if len(to_wait) > NEXT_LIMIT:
        out.append(f'\n그 밖에 {len(to_wait) - NEXT_LIMIT}건은 다음 보고서에 이어서 싣는다.')
    out += ['', '## 이미 받는 지원', '']
    out += [block(entry, today) for entry in receiving] or ['없음']
    out += ['', '## 키 없음·수집 오류', ''] + problems(state, key_warnings)
    ids = [entry['item']['id'] for entry in soon[:SOON_LIMIT] + new_can + to_check[:CHECK_LIMIT] + kept
           + to_wait[:NEXT_LIMIT]]
    return '\n'.join(out) + '\n', ids
