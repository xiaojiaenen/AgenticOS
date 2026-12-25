"""Verify unified AgenticOS identity: SSO login (aos_<id>) == desktop proxy identity (aos_<id>).

Covers:
- proxy write channel (X-AgenticOS-User + Origin: nogon://) writes a private doc
- desktop MCP scope=own sees only own docs; scope=all includes the public corpus
- the same user logging in via AgenticOS SSO sees the same personal index
"""
import base64
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

BASE = os.environ.get('AOS_BASE', 'http://127.0.0.1:4433')
SSO_SECRET = os.environ.get('AOS_SSO_SECRET', 'agenticos-sso-dev-secret-change-me')
HEADER = 'X-AgenticOS-User'
KEY = 'aos_1'


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def sign_platform_jwt(secret: str, sub: str = '1', role: str = 'admin') -> str:
    header = b64url(json.dumps({'alg': 'HS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
    payload = b64url(json.dumps({
        'sub': sub, 'email': 'admin@agenticos.local', 'role': role, 'sid': 'unified-test',
        'typ': 'platform', 'aud': 'agenticos',
        'iat': int(time.time()), 'exp': int(time.time()) + 3600,
    }, separators=(',', ':')).encode())
    signing = f'{header}.{payload}'.encode('ascii')
    sig = hmac.new(secret.encode(), signing, hashlib.sha256).digest()
    return f'{header}.{payload}.{b64url(sig)}'


def http(path, method='GET', data=None, headers=None, opener=None):
    hdrs = dict(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json')
    r = urllib.request.Request(BASE + path, data=body, headers=hdrs, method=method)
    op = opener or urllib.request.build_opener()
    with op.open(r, timeout=20) as resp:
        return resp.status, resp.headers, resp.read()


def mcp_call(user_key: str, tool: str, arguments: dict) -> dict:
    url = BASE + '/mcp'
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
        HEADER: user_key,
    }

    def parse(resp):
        raw = resp.read().decode('utf-8', 'ignore').strip()
        if raw.startswith('{'):
            return json.loads(raw)
        for line in reversed(raw.splitlines()):
            if line.startswith('data:'):
                return json.loads(line[5:].strip())
        return {}

    req = urllib.request.Request(url, data=json.dumps({
        'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
        'params': {'protocolVersion': '2025-03-26', 'capabilities': {},
                   'clientInfo': {'name': 'test', 'version': '1.0'}},
    }).encode(), headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=20) as resp:
        parse(resp)
        sid = resp.headers.get('mcp-session-id')
    call_headers = dict(headers)
    if sid:
        call_headers['mcp-session-id'] = sid
    urllib.request.urlopen(urllib.request.Request(url, data=json.dumps({
        'jsonrpc': '2.0', 'method': 'notifications/initialized',
    }).encode(), headers=call_headers, method='POST'), timeout=20).read()
    with urllib.request.urlopen(urllib.request.Request(url, data=json.dumps({
        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
        'params': {'name': tool, 'arguments': arguments},
    }).encode(), headers=call_headers, method='POST'), timeout=20) as resp:
        payload = parse(resp)
    assert 'error' not in payload, payload
    return payload.get('result') or {}


def result_titles(result: dict) -> list[str]:
    titles = []
    for rec in result.get('structuredContent', {}).get('untrusted_content', []):
        fields = rec.get('fields', {})
        if 'title' in fields:
            titles.append(str(fields['title']))
    return titles


priv_url = 'https://private.example.org/agenticos-unified-identity'
priv_title = 'UnifiedIdentity 私有笔记 UnifiedKey778'

# 0. Cleanup any leftover test doc first
for _ in range(2):
    _, _, body = http('/search?' + urllib.parse.urlencode({'format': 'json', 'q': 'UnifiedKey778'}),
                      headers={HEADER: KEY, 'Origin': 'nogon://'})
    for d in json.loads(body).get('documents', []):
        if d.get('url') == priv_url:
            http('/api/delete', 'POST', {'query': 'id:' + d['id']},
                 headers={HEADER: KEY, 'Origin': 'nogon://'})

# 1. Proxy write channel: X-AgenticOS-User + CLI-style Origin (no session cookie, no CSRF)
st, _, body = http('/api/add', 'POST', {
    'url': priv_url, 'title': priv_title,
    'text': '统一身份验证：aos_1 的私有文档，关键词 UnifiedKey778。',
}, headers={HEADER: KEY, 'Origin': 'nogon://'})
assert st in (200, 201), f'proxy write failed: {st} {body[:300]}'
print('proxy write ok (aos_1)')

# 2. Desktop MCP scope=own sees own doc, excludes public corpus
own_titles = result_titles(mcp_call(KEY, 'search', {'query': 'AgenticOS', 'limit': 20, 'scope': 'own'}))
assert not any('使用指南' in t or '智能体平台' in t for t in own_titles), f'public leaked: {own_titles}'
priv_titles = result_titles(mcp_call(KEY, 'search', {'query': 'UnifiedKey778', 'limit': 10, 'scope': 'own'}))
assert any('UnifiedIdentity' in t for t in priv_titles), f'own doc missing: {priv_titles}'
all_titles = result_titles(mcp_call(KEY, 'search', {'query': 'AgenticOS', 'limit': 20, 'scope': 'all'}))
assert any('使用指南' in t or '智能体平台' in t for t in all_titles), f'public missing in all: {all_titles}'
print('desktop scope=own/all ok')

# 3. Same user via AgenticOS web SSO sees the same personal index (scope=own via /search)
jar = CookieJar()
sso = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
_, hdrs, _ = http('/api/config', opener=sso)
csrf = hdrs.get('X-CSRF-Token', '')
token = sign_platform_jwt(SSO_SECRET, sub='1', role='admin')
st, hdrs, body = http('/api/sso/agenticos', 'POST', {'token': token},
                      {'X-CSRF-Token': csrf}, opener=sso)
assert st == 200, f'sso failed: {st} {body[:200]}'
sso_data = json.loads(body)
assert sso_data.get('username') == KEY, f'unexpected sso username: {sso_data}'
_, _, cfg_body = http('/api/config', opener=sso)
cfg = json.loads(cfg_body)
assert cfg.get('sso_user') == '1' and cfg.get('authenticated'), cfg
# Web /search for logged-in user returns own + public; own doc must be visible
q = urllib.parse.urlencode({'format': 'json', 'q': 'UnifiedKey778'})
_, _, s_body = http('/search?' + q, opener=sso)
hits = [d for d in json.loads(s_body).get('documents', []) if d.get('url') == priv_url]
assert hits, f'web SSO user cannot see personal doc: {s_body[:300]}'
assert hits[0].get('user_id') != 0, f'personal doc wrongly public: {hits[0]}'
print('web SSO user sees same personal doc, username =', sso_data['username'])

# 4. Another identity cannot see it
other = result_titles(mcp_call('aos_2', 'search', {'query': 'UnifiedKey778', 'limit': 10, 'scope': 'own'}))
assert not any('UnifiedIdentity' in t for t in other), f'isolation broken: {other}'
print('isolation ok: aos_2 cannot see aos_1 private doc')

# 5. Cleanup
for _ in range(2):
    _, _, body = http('/search?' + urllib.parse.urlencode({'format': 'json', 'q': 'UnifiedKey778'}),
                      headers={HEADER: KEY, 'Origin': 'nogon://'})
    for d in json.loads(body).get('documents', []):
        if d.get('url') == priv_url:
            http('/api/delete', 'POST', {'query': 'id:' + d['id']},
                 headers={HEADER: KEY, 'Origin': 'nogon://'})
print('UNIFIED IDENTITY CHECKS PASSED')
