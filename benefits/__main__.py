"""`python3 -B -m benefits <command>`.

  collect               fetch every source once and merge into data/benefits/items.json
  match                 count rule verdicts against the profile (prints counts only)
  report                write data/benefits/REPORT.md
  run                   collect, match, report
  brief [--limit N] [--next]
                        JSON: top candidates without a judgment, for the main session to read
                        (--next: programs between two application rounds)
  decide --file F       record the session's judgments [{id, verdict, reason, evidence_url}]

Commands that write take a lock (data/benefits/.lock); a second one exits 75.
"""
import argparse
import json
import sys
from pathlib import Path

from .common import (DaemonLock, Http, LockHeld, atomic_write, atomic_write_json, data_dir, ensure_dir, load_items,
                     load_keys, load_state, now_kst, read_json, save_state, stamp)
from .match import CAN, CHECK, NO, assess, brief, decide, load_profile
from .report import build
from .sources import collect

EXIT_LOCKED = 75
WRITES = {'collect', 'report', 'run', 'decide'}


def load_decisions(base):
    return (read_json(base / 'decisions.json', {}) or {}).get('decisions') or {}


def counts(items, decisions, profile, today):
    entries = assess(items, decisions, profile, today)
    out = {verdict: 0 for verdict in (CAN, CHECK, NO)}
    out.update({'다음 신청': 0, '이미 받음': 0})
    dropped = {}
    for entry in entries:
        if 'dropped' in entry:
            dropped[entry['dropped']] = dropped.get(entry['dropped'], 0) + 1
        elif entry['rule']['receiving']:
            out['이미 받음'] += 1
        elif entry['rule']['next_round'] and entry['verdict'] != NO:
            out['다음 신청'] += 1
        else:
            out[entry['verdict']] += 1
    return dict(out, dropped=dropped, total=len(entries))


def write_report(base, profile, now):
    state = load_state(base)
    text, ids = build(load_items(base), state, load_decisions(base), profile, now, load_keys(base)[1])
    atomic_write(base / 'REPORT.md', text)
    items = load_items(base)
    state['shown'] = {key: value for key, value in state['shown'].items() if key in items}
    for key in ids:
        state['shown'][key] = stamp(now)  # the latest showing, so a later 지원 가능 judgment counts as news
    save_state(base, state)
    return base / 'REPORT.md'


def main(argv=None, http=None, ach=None, now=None, base=None):
    parser = argparse.ArgumentParser(prog='python3 -B -m benefits', description='지원금·혜택 공고 수집과 판정')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('collect', 'match', 'report', 'run'):
        commands.add_parser(name)
    briefing = commands.add_parser('brief')
    briefing.add_argument('--limit', type=int, default=20)
    briefing.add_argument('--next', action='store_true')
    commands.add_parser('decide').add_argument('--file', required=True)
    args = parser.parse_args(argv)

    base, now = Path(base) if base else data_dir(), now or now_kst()
    lock = None
    if args.command in WRITES:
        try:
            lock = DaemonLock(ensure_dir(base) / '.lock').acquire()
        except LockHeld:
            print('다른 benefits 명령이 실행 중이다(data/benefits/.lock)', file=sys.stderr)
            return EXIT_LOCKED
    try:
        if args.command in ('collect', 'run'):
            keys, _ = load_keys(base)
            print(json.dumps({'collect': collect(base, http or Http(), keys, now)}, ensure_ascii=False))
        if args.command == 'collect':
            return 0
        profile = load_profile(now.date(), ach)
        items, decisions = load_items(base), load_decisions(base)
        if args.command in ('match', 'run'):
            print(json.dumps({'match': counts(items, decisions, profile, now.date())}, ensure_ascii=False))
        if args.command in ('report', 'run'):
            print(json.dumps({'report': str(write_report(base, profile, now))}, ensure_ascii=False))
        if args.command == 'brief':
            print(json.dumps(brief(items, decisions, profile, now.date(), max(args.limit, 0), args.next),
                             ensure_ascii=False, indent=2))
        if args.command == 'decide':
            try:
                entries = json.loads(Path(args.file).read_text(encoding='utf-8'))
            except (OSError, ValueError) as error:
                print(f'판단 파일을 읽지 못했다: {type(error).__name__}', file=sys.stderr)
                return 2
            problems = decide(entries, items, decisions, profile, stamp(now))
            if problems:
                print('\n'.join(problems), file=sys.stderr)
                return 2
            atomic_write_json(ensure_dir(base) / 'decisions.json', {'version': 1, 'decisions': decisions})
            print(json.dumps({'decided': len(entries)}, ensure_ascii=False))
        return 0
    finally:
        if lock:
            lock.release()


if __name__ == '__main__':
    sys.exit(main())
