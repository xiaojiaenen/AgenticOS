"""End-to-end smoke test for AgenticOS Search (SvelteKit frontend, public corpus, SSO)."""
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
USER = os.environ.get('AOS_ADMIN_USER', 'admin')
PASSWORD = os.environ.get('AOS_ADMIN_PASSWORD', 'agenticos123')
SSO_SECRET = os.environ.get('AOS_SSO_SECRET', 'agenticos-sso-dev-secret-change-me')


def client():
    jar = CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)), jar


def req(op, path, method='GET', data=None, csrf='', headers=None):
    hdrs = dict(headers or {})
    if csrf and method != 'GET':
        hdrs['X-CSRF-Token'] = csrf
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json')
    r = urllib.request.Request(BASE + path, data=body, headers=hdrs, method=method)
    with op.open(r, timeout=15) as resp:
        return resp.status, resp.headers, resp.read()


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def sign_platform_jwt(secret: str, sub: str = '1', role: str = 'admin', email: str = 'admin@agenticos.local') -> str:
    header = b64url(json.dumps({'alg': 'HS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
    payload = b64url(json.dumps({
        'sub': sub, 'email': email, 'role': role, 'sid': 'e2e-session',
        'typ': 'platform', 'aud': 'agenticos',
        'iat': int(time.time()), 'exp': int(time.time()) + 3600,
    }, separators=(',', ':')).encode())
    signing_input = f'{header}.{payload}'.encode('ascii')
    sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return f'{header}.{payload}.{b64url(sig)}'


admin, _ = client()
anon, _ = client()
sso, _ = client()

# 1. Frontend shell + brand assets
status, _, body = req(admin, '/')
html = body.decode('utf-8')
assert status == 200 and 'AgenticOS Search' in html, 'frontend shell missing'
for asset in ('/logo.svg', '/logo-animated.svg', '/favicon.ico'):
    st, _, b = req(admin, asset)
    assert st == 200 and len(b) > 100, f'asset {asset} failed'
for route in ('/admin', '/sso', '/auth'):
    st, _, b = req(admin, route)
    assert st == 200 and 'AgenticOS Search' in b.decode('utf-8', 'ignore'), f'route {route} failed'

# 2. Public config + CSRF
st, hdrs, body = req(admin, '/api/config')
cfg = json.loads(body)
csrf = hdrs.get('X-CSRF-Token', '')
assert st == 200 and cfg['title'] == 'AgenticOS Search' and cfg['public'] and csrf, 'config/csrf failed'
assert cfg.get('sso_enabled') is True, 'sso_enabled missing'
print('config:', cfg['title'], '| authMode:', cfg['authMode'], '| public:', cfg['public'], '| sso:', cfg['sso_enabled'])

# 3. AgenticOS SSO: exchange a platform JWT for a local admin session
st, hdrs, body = req(sso, '/api/config')
csrf_sso = hdrs.get('X-CSRF-Token', '')
token = sign_platform_jwt(SSO_SECRET)
st, hdrs, body = req(sso, '/api/sso/agenticos', 'POST', {'token': token}, csrf_sso)
assert st == 200, f'sso failed: {st} {body.decode()}'
sso_data = json.loads(body)
assert sso_data.get('ok') and sso_data.get('is_admin'), f'sso payload: {sso_data}'
st, hdrs, body = req(sso, '/api/config')
cfg_sso = json.loads(body)
assert cfg_sso['authenticated'] and cfg_sso['canConfigure'] and cfg_sso.get('sso_user') == '1', f'sso session: {cfg_sso}'
print('sso login:', sso_data['username'], '| is_admin:', sso_data['is_admin'])

# 4. Local admin login
st, hdrs, body = req(admin, '/api/login', 'POST', {'username': USER, 'password': PASSWORD}, csrf)
csrf = hdrs.get('X-CSRF-Token', csrf)
assert st == 200, f'login failed: {body.decode()}'
st, hdrs, body = req(admin, '/api/config')
cfg_admin = json.loads(body)
csrf = hdrs.get('X-CSRF-Token', csrf)
assert cfg_admin['authenticated'] and cfg_admin['canConfigure'], f'admin rights missing: {cfg_admin}'
print('admin:', cfg_admin['username'], '| canConfigure:', cfg_admin['canConfigure'])

# 5. Add a public corpus document (user_id = 0)
url = 'https://example.org/agenticos-search-smoke'
st, hdrs, body = req(admin, '/api/add', 'POST', {
    'url': url,
    'title': 'AgenticOS Search 公开语料冒烟测试',
    'text': '这是一条用于验证公开索引管理与匿名检索的测试正文，关键词 ZephyrQuasar777。',
    'label': '公共语料',
}, csrf, {'X-Nogon-Public': 'true'})
csrf = hdrs.get('X-CSRF-Token', csrf)
assert st == 201, f'add failed: {st} {body.decode()}'

# 6. Anonymous visitor can search it, and it belongs to the global baseline
q = urllib.parse.urlencode({'format': 'json', 'q': 'ZephyrQuasar777'})
st, _, body = req(anon, '/search?' + q)
res = json.loads(body)
hits = [d for d in res.get('documents', []) if d.get('url') == url]
assert hits and hits[0]['user_id'] == 0, f'public search failed: {res}'
doc_id = hits[0]['id']
print('public search hit:', hits[0]['title'], '| user_id:', hits[0]['user_id'])

# 7. Dry-run then delete
st, hdrs, body = req(admin, '/api/delete', 'POST', {'query': 'id:' + doc_id, 'dry_run': True}, csrf)
csrf = hdrs.get('X-CSRF-Token', csrf)
assert json.loads(body).get('matched') == 1, f'dry run failed: {body.decode()}'
st, hdrs, body = req(admin, '/api/delete', 'POST', {'query': 'id:' + doc_id}, csrf)
assert json.loads(body).get('deleted') == 1, f'delete failed: {body.decode()}'
st, _, body = req(anon, '/search?' + q)
assert not any(d.get('url') == url for d in json.loads(body).get('documents', [])), 'deleted doc still searchable'
print('ALL E2E CHECKS PASSED')
