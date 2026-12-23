"""온통청년 youth policies (key `youthcenter`, sent as `apiKeyNm`). A stub.

The response fields and their paths are not verified yet, so nothing is parsed: the first page is
saved (key redacted) to `data/benefits/raw/youthcenter-page1.json` for a person to check, and the
source reports "응답 형식 확인 필요".
"""
from ..common import atomic_write, redact
from .base import NeedsCheck

NAME = 'youthcenter'
SITE = 'youthcenter'
LABEL = '온통청년 청년정책'
KEY = 'youthcenter'
COMPLETE = False
URL = 'https://www.youthcenter.go.kr/go/ythip/getPlcy'
RAW = 'raw/youthcenter-page1.json'


def fetch(ctx):
    text = ctx.http.get_text(URL, {'apiKeyNm': ctx.key, 'pageNum': 1, 'pageSize': 10, 'rtnType': 'json'},
                             secrets=ctx.secrets)
    path = ctx.base / RAW
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(path, redact(text, ctx.secrets))
    raise NeedsCheck(f'응답 형식 확인 필요: data/benefits/{RAW}')
