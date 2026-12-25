"""P0-1 full-stack smoke test (WSL: frontend 3001 / backend 8001 / search 4433).

Flow: platform login -> desktop personal search (status/add/query) -> portal SSO ->
      extension write channel -> same personal index visible across channels.
"""
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.cookiejar import CookieJar

FE = 'http://127.0.0.1:3001'
API = 'http://127.0.0.1:8001'
SEARCH = 'http://127.0.0.1:4433'


def req(url, method='GET', data=None, headers=None, opener=None):
    hdrs = dict(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json')
    r = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    op = opener or urllib.request.build_opener()
    with op.open(r, timeout=25) as resp:
        return resp.status, resp.headers, resp.read()


# 1. Portal through Vite /psearch proxy
st, _, body = req(FE + '/psearch/')
assert st == 200 and 'AgenticOS Search' in body.decode('utf-8', 'ignore'), 'portal shell failed'
st, _, body = req(FE + '/psearch/install')
assert st == 200 and '<html' in body.decode('utf-8', 'ignore').lower(), 'install page failed'
st, hdrs, body = req(FE + '/psearch/ext/agenticos-search-ext-chrome.zip')
assert st == 200 and len(body) > 1_000_000, f'ext zip failed: {st} {len(body)}'
st, hdrs, body = req(FE + '/psearch/api/config')
cfg = json.loads(body)
assert cfg['basePath'] == '/psearch' and cfg.get('sso_enabled') is True, cfg
print('1. portal / install / ext zip / config via /psearch OK')

# 2. Platform register + login (backend)
email = f'p01-{uuid.uuid4().hex[:8]}@example.local'
st, _, body = req(API + '/api/v1/auth/register', 'POST', {
    'name': 'P01 User', 'email': email, 'password': 'secret123',
})
assert st == 201, f'register failed: {st} {body[:300]}'
reg = json.loads(body)
token = reg['access_token']
user_id = reg['user']['id']
auth = {'Authorization': f'Bearer {token}'}
print('2. platform user registered:', email, '| id:', user_id)

# 3. Desktop personal search channel via backend gateway
st, _, body = req(API + '/api/v1/desktop/nogon/status', headers=auth)
status = json.loads(body)
assert st == 200 and status.get('enabled') and status.get('reachable'), f'status: {body[:300]}'
print('3. desktop nogon/status:', status)

doc_url = f'https://notes.example.org/p01-{uuid.uuid4().hex[:6]}'
doc_title = 'P01 联调笔记 StackKey901'
st, _, body = req(API + '/api/v1/desktop/nogon/add', 'POST', {
    'url': doc_url, 'title': doc_title,
    'text': '全链路联调：桌面端写入个人索引，网页 SSO 与扩展应看到同一份文档 StackKey901。',
}, headers=auth)
assert st == 200, f'desktop add failed: {st} {body[:300]}'
print('4. desktop nogon/add ok')

st, _, body = req(API + '/api/v1/desktop/nogon/query', 'POST', {
    'tool': 'search', 'arguments': {'query': 'StackKey901', 'limit': 10, 'scope': 'own'},
}, headers=auth)
q = json.loads(body)
assert st == 200 and 'StackKey901' in json.dumps(q, ensure_ascii=False), f'desktop query failed: {body[:300]}'
print('5. desktop nogon/query (scope=own) found personal doc')

# 4. Portal SSO via /psearch/api/sso/agenticos (same-origin through Vite proxy)
jar = CookieJar()
sso_op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
st, hdrs, _ = req(FE + '/psearch/api/config', opener=sso_op)
csrf = hdrs.get('X-CSRF-Token', '')
st, hdrs, body = req(FE + '/psearch/api/sso/agenticos', 'POST', {'token': token},
                     {'X-CSRF-Token': csrf}, opener=sso_op)
assert st == 200, f'sso failed: {st} {body[:300]}'
sso_data = json.loads(body)
assert sso_data.get('ok') and sso_data.get('username') == f'aos_{user_id}', sso_data
print('6. portal SSO ok ->', sso_data)

st, _, body = req(FE + '/psearch/search?' + urllib.parse.urlencode({'format': 'json', 'q': 'StackKey901'}),
                  opener=sso_op)
hits = [d for d in json.loads(body).get('documents', []) if d.get('url') == doc_url]
assert hits, f'web SSO user cannot see personal doc: {body[:300]}'
print('7. web SSO sees same personal index doc, user_id =', hits[0].get('user_id'))

# 5. Extension write channel (proxy identity + CLI Origin, same as Nogon extension)
ext_url = f'https://notes.example.org/ext-{uuid.uuid4().hex[:6]}'
st, _, body = req(SEARCH + '/psearch/api/add', 'POST', {
    'url': ext_url, 'title': '扩展采集笔记 ExtKey902',
    'text': '浏览器扩展写入个人索引，桌面端应能搜到 ExtKey902。',
}, headers={'X-AgenticOS-User': f'aos_{user_id}', 'Origin': 'nogon://'})
assert st in (200, 201), f'ext add failed: {st} {body[:300]}'
st, _, body = req(API + '/api/v1/desktop/nogon/query', 'POST', {
    'tool': 'search', 'arguments': {'query': 'ExtKey902', 'limit': 10, 'scope': 'own'},
}, headers=auth)
assert st == 200 and 'ExtKey902' in json.dumps(json.loads(body), ensure_ascii=False), 'desktop cannot see ext doc'
print('8. extension write -> desktop personal search sees it (same index)')

# 6. Cleanup personal docs (admin delete via platform token is not allowed; delete via search admin login)
print('FULLSTACK P0-1 CHECKS PASSED')
print('CLEANUP_URLS:', doc_url, ext_url)
