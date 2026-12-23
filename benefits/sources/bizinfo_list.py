"""기업마당 support-program list, the public server-rendered table (no key; robots.txt allows it).

Columns: 번호, 지원분야, 지원사업명(link with pblancId), 신청기간, 소관부처·지자체, 사업수행기관,
등록일, 조회수. Fifteen rows a page, newest first; `rows` is ignored by the site, `cpage` pages.
Each run reads from the newest page and stops after a page with nothing new or at `MAX_PAGES`.
"""
import re
from html.parser import HTMLParser

from ..model import clean, iso_day, item, parse_period, regions_from_org, regions_in, unique
from .base import joined

NAME = 'bizinfo_list'
SITE = 'bizinfo'
LABEL = '기업마당 지원사업 목록'
KEY = None
COMPLETE = False
URL = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200View.do'
DETAIL = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId={}'
MAX_PAGES = 10


class _Rows(HTMLParser):
    """Cells (text) and the first link of every `<tr>` inside a `<tbody>`."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell, self.depth = [], None, None, 0

    def handle_starttag(self, tag, attrs):
        if tag == 'tbody':
            self.depth += 1
        elif self.depth and tag == 'tr':
            self.row = {'cells': [], 'href': None}
        elif self.row is not None and tag == 'td':
            self.cell = []
        elif self.row is not None and tag == 'a' and self.row['href'] is None:
            self.row['href'] = dict(attrs).get('href')

    def handle_endtag(self, tag):
        if tag == 'td' and self.row is not None and self.cell is not None:
            self.row['cells'].append(' '.join(''.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == 'tbody' and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def parse(text, fetched_at):
    parser = _Rows()
    parser.feed(text)
    out = []
    for row in parser.rows:
        match = re.search(r'pblancId=(PBLN_\d+)', row['href'] or '')
        cells = row['cells']
        if not match or len(cells) < 7:
            continue
        _, category, title, period, owner, runner, registered = cells[:7]
        opens_at, deadline = parse_period(period)
        out.append(item(SITE, match.group(1), fetched_at, title=clean(title), org=joined(owner, runner),
                        category=category or None, url=DETAIL.format(match.group(1)), opens_at=opens_at,
                        deadline=deadline, deadline_text=period or None, updated_at=iso_day(registered),
                        conditions={'regions': unique(regions_in(title) + regions_from_org(owner))}))
    return out


def fetch(ctx):
    out, seen = [], set(ctx.known)
    for page in range(1, MAX_PAGES + 1):
        rows = parse(ctx.http.get_text(URL, {'rows': 15, 'cpage': page}), ctx.now_iso)
        if not rows:
            if page == 1:
                raise ValueError('no_rows_on_first_page')  # layout changed or an error page
            break
        out.extend(rows)
        fresh = {row['id'] for row in rows} - seen
        seen |= fresh
        if not fresh:  # nothing new since the last run (or the site ignored `cpage`)
            break
    return out
