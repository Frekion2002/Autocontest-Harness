"""K-Startup open announcements, RSS feed (no key).

The feed carries only title, link, pubDate and author, so items stay unknown on everything else.
K-Startup's list and detail pages are not fetched (their robots.txt disallows them); the feed is
the only keyless use. The feed lists every open announcement, so one that leaves it is closed.
"""
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from ..common import KST
from ..model import clean, item, regions_in

NAME = 'kstartup_rss'
SITE = 'kstartup'
LABEL = 'K-Startup 모집중 공고(RSS)'
KEY = None
COMPLETE = True
URL = 'https://www.k-startup.go.kr/web/contents/rss/bizpbanc-ongoing.do'
VIEW = 'https://www.k-startup.go.kr/web/contents/bizpbanc-ongoing.do?schM=view&id={}'


def parse(body, fetched_at):
    if b'<!DOCTYPE' in body[:1024].upper() or b'<!ENTITY' in body.upper():
        raise ValueError('rss_with_dtd')  # no entity expansion from a fetched document
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise ValueError('invalid_rss') from None
    out = []
    for node in root.iter('item'):
        match = re.search(r'[?&]id=(\d+)', node.findtext('link') or '')
        title = clean(node.findtext('title'))
        if not match or not title:
            continue
        posted = None
        try:
            posted = parsedate_to_datetime(node.findtext('pubDate') or '').astimezone(KST).date().isoformat()
        except (TypeError, ValueError):
            pass
        # `author` is the staff member who posted it: a personal name, not kept.
        out.append(item(SITE, match.group(1), fetched_at, title=title, url=VIEW.format(match.group(1)),
                        updated_at=posted, conditions={'regions': regions_in(title)}))
    return out


def fetch(ctx):
    _, body = ctx.http.get(URL)
    return parse(body, ctx.now_iso)
