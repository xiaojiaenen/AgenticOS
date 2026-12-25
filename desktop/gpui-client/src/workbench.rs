//! Loopback-only local HTTP server for user-generated HTML workbenches.
//!
//! Hard requirement: a generated workbench may only be opened on `127.0.0.1`;
//! other devices on the LAN must never be able to reach it. Enforcement:
//!
//! - Bind address is hardcoded to `("127.0.0.1", 0)` — no host configuration;
//! - Every launch mints a random 128-bit token in the URL path segment, so
//!   relative assets (`./assets/app.js`) inherit the prefix naturally;
//! - `Host` header must be `127.0.0.1:<port>` or `localhost:<port>`, blocking
//!   DNS rebinding;
//! - Request path is confined to the workbench root, blocking `..` traversal;
//! - Windows opens Chromium browsers with `--app=<url>` (standalone window),
//!   falling back to the system default browser.

use std::fs;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread::{self, JoinHandle};
use std::time::Duration;

pub const LOOPBACK_HOST: &str = "127.0.0.1";
const MAX_HEADER_BYTES: usize = 16 * 1024;
const MAX_FILE_BYTES: u64 = 32 * 1024 * 1024;

/// A single running local workbench. Dropping it stops the loopback listener.
pub struct LocalWorkbench {
    pub url: String,
    #[allow(dead_code)] // inspected by loopback security tests
    pub token: String,
    #[allow(dead_code)] // inspected by loopback security tests
    pub port: u16,
    stop: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl Drop for LocalWorkbench {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

impl LocalWorkbench {
    /// Start serving `root` on an ephemeral loopback port only.
    pub fn start(root: PathBuf) -> Result<Self, String> {
        let root = root
            .canonicalize()
            .map_err(|e| format!("工作台目录不存在：{e}"))?;
        if !root.is_dir() {
            return Err("工作台路径不是目录".into());
        }
        // Hardcoded loopback: never 0.0.0.0, never a LAN interface.
        let listener = TcpListener::bind((LOOPBACK_HOST, 0))
            .map_err(|e| format!("绑定本机回环地址失败：{e}"))?;
        let port = listener.local_addr().map_err(|e| e.to_string())?.port();
        let token = uuid::Uuid::new_v4().simple().to_string();
        let url = format!("http://{LOOPBACK_HOST}:{port}/{token}/");
        let stop = Arc::new(AtomicBool::new(false));
        let thread_stop = Arc::clone(&stop);
        let thread_root = root.clone();
        let thread_token = token.clone();
        let handle = thread::Builder::new()
            .name("agenticos-workbench-http".into())
            .spawn(move || {
                let _ = listener.set_nonblocking(true);
                while !thread_stop.load(Ordering::Relaxed) {
                    match listener.accept() {
                        Ok((stream, _peer)) => serve_one(stream, &thread_root, &thread_token, port),
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                            thread::sleep(Duration::from_millis(40));
                        }
                        Err(_) => break,
                    }
                }
            })
            .map_err(|e| format!("启动本地工作台服务失败：{e}"))?;
        Ok(Self {
            url,
            token,
            port,
            stop,
            handle: Some(handle),
        })
    }

    /// URL for a specific HTML entry inside the served root.
    pub fn url_for(&self, rel: &str) -> String {
        format!("{}{}", self.url, rel.trim_start_matches('/'))
    }
}

fn serve_one(mut stream: TcpStream, root: &Path, token: &str, port: u16) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let mut buf = Vec::new();
    let mut chunk = [0u8; 2048];
    while buf.len() < MAX_HEADER_BYTES {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&chunk[..n]);
                if buf.windows(4).any(|w| w == b"\r\n\r\n") {
                    break;
                }
            }
            Err(_) => break,
        }
    }
    let header_end = match buf.windows(4).position(|w| w == b"\r\n\r\n") {
        Some(pos) => pos,
        None => return,
    };
    let header = String::from_utf8_lossy(&buf[..header_end]);
    let mut lines = header.lines();
    let request_line = lines.next().unwrap_or("");
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("");
    let target = parts.next().unwrap_or("");
    let host = lines
        .find_map(|line| {
            let (k, v) = line.split_once(':')?;
            (k.eq_ignore_ascii_case("host")).then_some(v.trim())
        })
        .unwrap_or("");

    let (status, content_type, body): (&str, &str, Vec<u8>) = if method != "GET" && method != "HEAD" {
        ("405 Method Not Allowed", "text/plain; charset=utf-8", b"Method Not Allowed".to_vec())
    } else if !is_loopback_host(host, port) {
        ("403 Forbidden", "text/plain; charset=utf-8", "仅允许本机 127.0.0.1 访问".as_bytes().to_vec())
    } else {
        match resolve_workbench_file(root, token, target) {
            Ok(path) => {
                if let Ok(meta) = fs::metadata(&path) {
                    if meta.len() <= MAX_FILE_BYTES {
                        match fs::read(&path) {
                            Ok(bytes) => (
                                "200 OK",
                                mime_for(&path),
                                bytes,
                            ),
                            Err(_) => ("404 Not Found", "text/plain; charset=utf-8", b"Not Found".to_vec()),
                        }
                    } else {
                        ("413 Payload Too Large", "text/plain; charset=utf-8", b"Too Large".to_vec())
                    }
                } else {
                    ("404 Not Found", "text/plain; charset=utf-8", b"Not Found".to_vec())
                }
            }
            Err(code) => (
                code,
                "text/plain; charset=utf-8",
                format!("{code}\n").into_bytes(),
            ),
        }
    };
    let response = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n",
        body.len()
    );
    let mut out = response.into_bytes();
    if method != "HEAD" {
        out.extend_from_slice(&body);
    }
    let _ = stream.write_all(&out);
    let _ = stream.flush();
}

fn is_loopback_host(host: &str, port: u16) -> bool {
    let expected = format!("127.0.0.1:{port}");
    let localhost = format!("localhost:{port}");
    host.eq_ignore_ascii_case(&expected) || host.eq_ignore_ascii_case(&localhost)
}

/// Resolve `<path>/<token>/<rel>` into a file under `root` or return an HTTP status line.
fn resolve_workbench_file(root: &Path, token: &str, target: &str) -> Result<PathBuf, &'static str> {
    let path_only = target.split('?').next().unwrap_or("");
    let prefix = format!("/{token}/");
    let rel = if path_only == format!("/{token}") {
        ""
    } else if let Some(rest) = path_only.strip_prefix(&prefix) {
        rest
    } else {
        return Err("403 Forbidden");
    };
    let decoded = percent_decode(rel);
    if decoded.contains('\\') || decoded.contains('\0') {
        return Err("403 Forbidden");
    }
    let mut candidate = root.to_path_buf();
    for segment in decoded.split('/') {
        if segment.is_empty() || segment == "." {
            continue;
        }
        if segment == ".." {
            return Err("403 Forbidden");
        }
        candidate.push(segment);
    }
    if candidate == root {
        candidate.push("index.html");
    }
    let resolved = candidate.canonicalize().map_err(|_| "404 Not Found")?;
    // Canonical root was already resolved; symlinks must not escape it.
    if !resolved.starts_with(root) {
        return Err("403 Forbidden");
    }
    if resolved.is_dir() {
        let index = resolved.join("index.html");
        return if index.starts_with(root) && index.is_file() {
            Ok(index)
        } else {
            Err("404 Not Found")
        };
    }
    Ok(resolved)
}

fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push(hi << 4 | lo);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn mime_for(path: &Path) -> &'static str {
    match path.extension().and_then(|e| e.to_str()).unwrap_or("") {
        "html" | "htm" => "text/html; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "json" => "application/json; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "webp" => "image/webp",
        "ico" => "image/x-icon",
        "woff" => "font/woff",
        "woff2" => "font/woff2",
        "txt" | "md" => "text/plain; charset=utf-8",
        "csv" => "text/csv; charset=utf-8",
        _ => "application/octet-stream",
    }
}

/// Open the loopback URL in a standalone browser window (`--app=...`).
pub fn open_workbench_app(url: &str) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    {
        let candidates = [
            std::env::var("LOCALAPPDATA")
                .ok()
                .map(|p| PathBuf::from(p).join("Programs/Microsoft/Edge/Application/msedge.exe")),
            Some(PathBuf::from(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")),
            Some(PathBuf::from(r"C:\Program Files\Google\Chrome\Application\chrome.exe")),
            std::env::var("LOCALAPPDATA")
                .ok()
                .map(|p| PathBuf::from(p).join("Google/Chrome/Application/chrome.exe")),
            Some(PathBuf::from(r"C:\Program Files (x86)\Tencent\QQBrowser\QQBrowser.exe")),
        ];
        for exe in candidates.into_iter().flatten() {
            if exe.is_file() {
                if Command::new(&exe).arg(format!("--app={url}")).spawn().is_ok() {
                    return Ok(());
                }
            }
        }
    }
    #[cfg(target_os = "linux")]
    {
        for exe in ["google-chrome", "chromium", "chromium-browser", "microsoft-edge"] {
            if Command::new(exe).arg(format!("--app={url}")).spawn().is_ok() {
                return Ok(());
            }
        }
    }
    crate::web_login::open_browser(url)
}

/// A locally generated HTML workbench discoverable in the workspace.
#[derive(Clone, Debug)]
pub struct WorkbenchEntry {
    pub name: String,
    pub path: PathBuf,
    pub modified: Option<std::time::SystemTime>,
}

/// Scan `workbenches/` and `outputs/` under `workspace` for generated HTML.
pub fn scan_workbenches(workspace: &Path) -> Vec<WorkbenchEntry> {
    let mut found: Vec<WorkbenchEntry> = Vec::new();
    for dir in ["workbenches", "outputs"] {
        let base = workspace.join(dir);
        if !base.is_dir() {
            continue;
        }
        let mut stack = vec![base.clone()];
        while let Some(current) = stack.pop() {
            let Ok(entries) = fs::read_dir(&current) else { continue };
            for entry in entries.flatten() {
                let path = entry.path();
                let Ok(ft) = entry.file_type() else { continue };
                if ft.is_dir() {
                    let name = entry.file_name().to_string_lossy().into_owned();
                    if name == "node_modules" || name == ".git" || name == "target" {
                        continue;
                    }
                    stack.push(path);
                } else if ft.is_file()
                    && path.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case("html"))
                {
                    let name = path
                        .strip_prefix(&base)
                        .unwrap_or(&path)
                        .to_string_lossy()
                        .replace('\\', "/");
                    let modified = entry.metadata().and_then(|m| m.modified()).ok();
                    found.push(WorkbenchEntry { name, path, modified });
                }
            }
        }
    }
    found.sort_by(|a, b| b.modified.cmp(&a.modified).then_with(|| a.name.cmp(&b.name)));
    found.truncate(50);
    found
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WorkbenchTemplate {
    CsvTable,
    TaskBoard,
    Blank,
}

impl WorkbenchTemplate {
    pub const ALL: [Self; 3] = [Self::CsvTable, Self::TaskBoard, Self::Blank];

    pub fn label(self) -> &'static str {
        match self {
            Self::CsvTable => "表格 / CSV 分析台",
            Self::TaskBoard => "个人任务看板",
            Self::Blank => "空白 HTML 画布",
        }
    }

    pub fn description(self) -> &'static str {
        match self {
            Self::CsvTable => "导入本地 CSV，筛选、排序、查看列统计，纯浏览器本地处理",
            Self::TaskBoard => "任务清单与进度统计，自动保存在本机浏览器",
            Self::Blank => "带基础样式的空白页面，交给 Agent 继续补全或自己编辑",
        }
    }

    fn html(self, title: &str) -> String {
        let head = format!(
            "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">\
<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\
<title>{title}</title><style>\
:root{{--bg:#f7f7f5;--card:#fff;--ink:#1c1b19;--muted:#78756e;--line:#e8e6e0;--accent:#2f6feb}}\
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);\
font:14px/1.6 -apple-system,BlinkMacSystemFont,\"Segoe UI\",\"Microsoft YaHei\",sans-serif}}\
header{{padding:20px 28px;border-bottom:1px solid var(--line);background:var(--card);\
display:flex;align-items:center;justify-content:space-between;gap:16px}}\
h1{{margin:0;font-size:18px;font-weight:600}}h2{{margin:0 0 12px;font-size:14px;font-weight:600}}\
.sub{{color:var(--muted);font-size:12px}}main{{padding:24px 28px;max-width:1200px;margin:0 auto}}\
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px}}\
button,input,select{{font:inherit}}button{{background:var(--accent);color:#fff;border:0;border-radius:8px;\
padding:8px 14px;cursor:pointer}}button.alt{{background:#f0eee9;color:var(--ink)}}\
input,select{{border:1px solid var(--line);border-radius:8px;padding:7px 10px;background:#fff}}\
table{{border-collapse:collapse;width:100%;font-size:12.5px}}th,td{{border-bottom:1px solid var(--line);\
padding:7px 10px;text-align:left;white-space:nowrap}}th{{background:#faf9f6;position:sticky;top:0}}\
.row{{display:flex;gap:10px;align-items:center;flex-wrap:wrap}}.stats{{display:flex;gap:12px;flex-wrap:wrap}}\
.stat{{background:#faf9f6;border:1px solid var(--line);border-radius:10px;padding:12px 16px;min-width:120px}}\
.stat b{{display:block;font-size:20px}}.empty{{color:var(--muted);padding:28px;text-align:center}}\
</style></head><body><header><div><h1>{title}</h1><div class=\"sub\">AgenticOS 本机工作台 · 仅 127.0.0.1 访问</div></div>\
<span class=\"sub\" id=\"stamp\"></span></header><main>"
        );
        let body = match self {
            Self::CsvTable => r#"
<div class="card"><div class="row">
  <input type="file" id="file" accept=".csv,.txt">
  <input id="q" placeholder="全文筛选…" style="min-width:220px">
  <button class="alt" id="demo">示例数据</button>
  <button class="alt" id="export">导出筛选结果</button>
  <button class="alt" id="clear">清空</button>
  <span class="sub" id="meta">尚未导入文件</span>
</div></div>
<div class="stats" id="stats"></div>
<div class="card" style="overflow:auto;max-height:60vh"><div id="view" class="empty">导入 CSV 后在这里查看与筛选数据</div></div>
<script>
let rows=[],heads=[];
function parseCSV(text){
  const out=[];let row=[],cell='',q=false;
  text=text.replace(/^\uFEFF/,'');
  for(let i=0;i<text.length;i++){
    const c=text[i];
    if(q){ if(c==='"'){ if(text[i+1]==='"'){cell+='"';i++;} else q=false; } else cell+=c; }
    else if(c==='"') q=true;
    else if(c===','){row.push(cell);cell='';}
    else if(c==='\n'){row.push(cell.replace(/\r$/,''));out.push(row);row=[];cell='';}
    else cell+=c;
  }
  if(cell||row.length){row.push(cell.replace(/\r$/,''));out.push(row);}
  return out.filter(r=>r.some(v=>v.trim()!==''));
}
function render(){
  const q=document.getElementById('q').value.trim().toLowerCase();
  const data=q?rows.filter(r=>r.some(v=>v.toLowerCase().includes(q))):rows;
  document.getElementById('meta').textContent=`共 ${data.length} 行 / ${heads.length} 列`+(q?`（筛选自 ${rows.length} 行）`:'');
  document.getElementById('stats').innerHTML=heads.map((h,c)=>{
    const vals=data.map(r=>r[c]??'').filter(Boolean);
    const nums=vals.map(v=>Number(v.replace(/[,¥$%]/g,''))).filter(v=>Number.isFinite(v));
    const sum=nums.reduce((a,b)=>a+b,0);
    return `<div class="stat"><span class="sub">${h}</span><b>${nums.length===vals.length&&nums.length?sum.toLocaleString():vals.length+' 项'}</b></div>`;
  }).join('');
  document.getElementById('view').className=data.length?'':'empty';
  if(!data.length){document.getElementById('view').textContent='没有匹配的数据';return;}
  document.getElementById('view').innerHTML='<table><thead><tr>'+heads.map(h=>`<th>${h}</th>`).join('')+
    '</tr></thead><tbody>'+data.slice(0,500).map(r=>'<tr>'+heads.map((_,c)=>`<td>${r[c]??''}</td>`).join('')+'</tr>').join('')+
    '</tbody></table>'+(data.length>500?`<p class="sub">仅显示前 500 行</p>`:'');
}
document.getElementById('file').onchange=e=>{
  const f=e.target.files[0];if(!f)return;
  const r=new FileReader();
  r.onload=()=>{const all=parseCSV(String(r.result));heads=all.shift()||[];rows=all;render();};
  r.readAsText(f,'utf-8');
};
document.getElementById('q').oninput=render;
document.getElementById('demo').onclick=()=>{
  heads=['月份','销售额','订单数'];
  rows=[['1月','12000','32'],['2月','15800','41'],['3月','14250','38'],['4月','18900','47']];
  render();
};
document.getElementById('export').onclick=()=>{
  const q=document.getElementById('q').value.trim().toLowerCase();
  const data=q?rows.filter(r=>r.some(v=>v.toLowerCase().includes(q))):rows;
  const csv=[heads,...data].map(r=>r.map(v=>'"'+String(v??'').replace(/"/g,'""')+'"').join(',')).join('\r\n');
  const blob=new Blob(['\uFEFF'+csv],{type:'text/csv;charset=utf-8'});
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='工作台导出.csv';a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
document.getElementById('clear').onclick=()=>{document.getElementById('q').value='';rows=[];heads=[];render();document.getElementById('meta').textContent='尚未导入文件';};
document.getElementById('stamp').textContent=new Date().toLocaleString('zh-CN');
</script>"#,
            Self::TaskBoard => r#"
<div class="card"><div class="row">
  <input id="task" placeholder="添加一项任务，回车确认" style="flex:1;min-width:240px">
  <button id="add">添加</button>
  <button class="alt" id="export">导出 CSV</button>
  <button class="alt" id="clean">清除已完成</button>
</div></div>
<div class="stats" id="stats"></div>
<div class="card" id="list"></div>
<script>
const KEY='agenticos-workbench-tasks';
let tasks=[];try{tasks=JSON.parse(localStorage.getItem(KEY)||'[]');}catch(e){tasks=[];}
function save(){localStorage.setItem(KEY,JSON.stringify(tasks));render();}
function render(){
  const done=tasks.filter(t=>t.done).length;
  document.getElementById('stats').innerHTML=
    `<div class="stat"><span class="sub">总任务</span><b>${tasks.length}</b></div>`+
    `<div class="stat"><span class="sub">已完成</span><b>${done}</b></div>`+
    `<div class="stat"><span class="sub">完成率</span><b>${tasks.length?Math.round(done/tasks.length*100):0}%</b></div>`;
  const box=document.getElementById('list');
  if(!tasks.length){box.innerHTML='<div class="empty">还没有任务，先添加一条吧</div>';return;}
  box.innerHTML=tasks.map((t,i)=>
    `<div class="row" style="padding:8px 0;border-bottom:1px solid var(--line)">`+
    `<input type="checkbox" data-i="${i}" ${t.done?'checked':''}>`+
    `<span style="flex:1;${t.done?'text-decoration:line-through;color:var(--muted)':''}">${t.text}</span>`+
    `<button class="alt" data-del="${i}">删除</button></div>`).join('');
  box.querySelectorAll('input[type=checkbox]').forEach(el=>el.onchange=()=>{tasks[+el.dataset.i].done=el.checked;save();});
  box.querySelectorAll('[data-del]').forEach(el=>el.onclick=()=>{tasks.splice(+el.dataset.del,1);save();});
}
function add(){const el=document.getElementById('task');const v=el.value.trim();if(!v)return;tasks.push({text:v,done:false});el.value='';save();}
document.getElementById('add').onclick=add;
document.getElementById('task').onkeydown=e=>{if(e.key==='Enter')add();};
document.getElementById('clean').onclick=()=>{tasks=tasks.filter(t=>!t.done);save();};
document.getElementById('export').onclick=()=>{
  const csv=['任务,状态',...tasks.map(t=>'"'+t.text.replace(/"/g,'""')+'",'+(t.done?'已完成':'待办'))].join('\r\n');
  const blob=new Blob(['\uFEFF'+csv],{type:'text/csv;charset=utf-8'});
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='任务看板.csv';a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
document.getElementById('stamp').textContent=new Date().toLocaleString('zh-CN');
render();
</script>"#,
            Self::Blank => r#"
<div class="card"><h2>从这里开始</h2>
<p class="sub">可以直接编辑本 HTML 文件，或在对话里告诉 Agent：「帮我把 workbenches/ 里的这个工作台改成……」</p>
<div class="row" style="margin-bottom:14px">
  <button class="alt" id="add-stat">插入数据卡片</button>
  <button class="alt" id="add-todo">插入待办清单</button>
  <button class="alt" id="add-action">插入可执行按钮</button>
</div>
<div id="app"></div></div>
<script>
document.getElementById('stamp').textContent=new Date().toLocaleString('zh-CN');
const app=document.getElementById('app');
document.getElementById('add-stat').onclick=()=>{
  const d=document.createElement('div');d.className='stat';
  d.innerHTML='<span class="sub">示例指标</span><b id="metric">0</b>';app.appendChild(d);
  let n=0;const b=document.createElement('button');b.className='alt';b.textContent='+1';
  b.onclick=()=>{d.querySelector('#metric').textContent=++n;};app.appendChild(b);
};
document.getElementById('add-todo').onclick=()=>{
  const box=document.createElement('div');box.className='card';
  box.innerHTML='<input placeholder="输入待办，回车添加" style="width:100%"><div class="sub" style="margin-top:8px"></div>';
  const input=box.querySelector('input'),out=box.querySelector('.sub');
  input.onkeydown=e=>{if(e.key==='Enter'&&input.value.trim()){out.textContent+='✓ '+input.value.trim()+'  ';input.value='';}};
  app.appendChild(box);
};
document.getElementById('add-action').onclick=()=>{
  const b=document.createElement('button');b.textContent='点击运行';
  b.onclick=()=>{b.textContent='已执行 '+new Date().toLocaleTimeString('zh-CN');};app.appendChild(b);
};
</script>"#,
        };
        let tail = "</main></body></html>";
        format!("{head}{body}{tail}")
    }
}

/// Create a new standalone HTML workbench under `<workspace>/workbenches/`.
pub fn create_workbench(workspace: &Path, template: WorkbenchTemplate) -> Result<PathBuf, String> {
    let dir = workspace.join("workbenches");
    fs::create_dir_all(&dir).map_err(|e| format!("创建工作台目录失败：{e}"))?;
    let tag = &uuid::Uuid::new_v4().simple().to_string()[..8];
    let name = format!("工作台-{}-{}.html", template.label(), tag)
        .replace(['/', '\\', ':'], "-");
    let path = dir.join(name);
    if path.exists() {
        return Err("同名工作台已存在，请稍后重试".into());
    }
    let title = path
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("AgenticOS 工作台");
    let html = template.html(title);
    fs::write(&path, html).map_err(|e| format!("写入工作台 HTML 失败：{e}"))?;
    Ok(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn write_fixture(root: &Path) {
        fs::create_dir_all(root.join("assets")).unwrap();
        fs::write(root.join("index.html"), "<html><body>workbench</body></html>").unwrap();
        fs::write(root.join("assets/app.css"), "body{color:red}").unwrap();
        fs::write(root.parent().unwrap().join("secret.txt"), "top-secret").unwrap();
    }

    fn http_get(port: u16, host: &str, path: &str) -> (String, String) {
        let mut stream = TcpStream::connect((LOOPBACK_HOST, port)).unwrap();
        let req = format!("GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n");
        stream.write_all(req.as_bytes()).unwrap();
        let mut out = Vec::new();
        stream.read_to_end(&mut out).unwrap();
        let text = String::from_utf8_lossy(&out).into_owned();
        let head = text.split("\r\n\r\n").next().unwrap_or("").to_string();
        let body = text.split("\r\n\r\n").nth(1).unwrap_or("").to_string();
        (head, body)
    }

    #[test]
    fn binds_loopback_only_and_serves_assets() {
        let base = std::env::temp_dir().join(format!("aos-wb-{}", uuid::Uuid::new_v4().simple()));
        let root = base.join("workbenches/demo");
        fs::create_dir_all(&root).unwrap();
        write_fixture(&root);
        let wb = LocalWorkbench::start(root.clone()).expect("start");
        assert!(wb.url.starts_with("http://127.0.0.1:"), "{}", wb.url);
        assert_eq!(wb.url, format!("http://127.0.0.1:{}/{}/", wb.port, wb.token));

        let (head, body) = http_get(wb.port, &format!("127.0.0.1:{}", wb.port), &format!("/{}/", wb.token));
        assert!(head.starts_with("HTTP/1.1 200 OK"), "{head}");
        assert!(body.contains("workbench"));

        let (head, body) = http_get(
            wb.port,
            &format!("127.0.0.1:{}", wb.port),
            &format!("/{}/assets/app.css", wb.token),
        );
        assert!(head.starts_with("HTTP/1.1 200 OK"));
        assert!(head.contains("text/css"));
        assert_eq!(body, "body{color:red}");

        drop(wb);
        fs::remove_dir_all(&base).ok();
    }

    #[test]
    fn blocks_foreign_host_bad_token_and_traversal() {
        let base = std::env::temp_dir().join(format!("aos-wb-{}", uuid::Uuid::new_v4().simple()));
        let root = base.join("workbenches/demo");
        fs::create_dir_all(&root).unwrap();
        write_fixture(&root);
        let wb = LocalWorkbench::start(root.clone()).expect("start");

        let (head, _) = http_get(wb.port, &format!("192.168.1.20:{}", wb.port), &format!("/{}/", wb.token));
        assert!(head.starts_with("HTTP/1.1 403 Forbidden"), "LAN Host must be blocked: {head}");

        let (head, _) = http_get(wb.port, &format!("evil.example:{}", wb.port), &format!("/{}/", wb.token));
        assert!(head.starts_with("HTTP/1.1 403 Forbidden"), "DNS rebinding must be blocked: {head}");

        let (head, _) = http_get(wb.port, &format!("127.0.0.1:{}", wb.port), "/wrong-token/");
        assert!(head.starts_with("HTTP/1.1 403 Forbidden"), "bad token must be blocked: {head}");

        let (head, body) = http_get(
            wb.port,
            &format!("127.0.0.1:{}", wb.port),
            &format!("/{}/../../secret.txt", wb.token),
        );
        assert!(head.starts_with("HTTP/1.1 403 Forbidden"), "traversal must be blocked: {head}");
        assert!(!body.contains("top-secret"));

        drop(wb);
        fs::remove_dir_all(&base).ok();
    }

    #[test]
    fn scans_generated_html_workbenches() {
        let base = std::env::temp_dir().join(format!("aos-wb-scan-{}", uuid::Uuid::new_v4().simple()));
        let wb_dir = base.join("workbenches");
        fs::create_dir_all(wb_dir.join("sales")).unwrap();
        fs::write(wb_dir.join("sales/index.html"), "<html></html>").unwrap();
        fs::write(wb_dir.join("notes.txt"), "ignore").unwrap();
        let list = scan_workbenches(&base);
        assert_eq!(list.len(), 1);
        assert_eq!(list[0].name, "sales/index.html");
        fs::remove_dir_all(&base).ok();
    }

    #[test]
    fn creates_template_workbench_discoverable_by_scan() {
        let base = std::env::temp_dir().join(format!("aos-wb-create-{}", uuid::Uuid::new_v4().simple()));
        for template in WorkbenchTemplate::ALL {
            let path = create_workbench(&base, template).unwrap();
            assert!(path.is_file());
            assert_eq!(path.parent().unwrap(), base.join("workbenches"));
            let html = fs::read_to_string(&path).unwrap();
            assert!(html.contains("<!doctype html>"));
            assert!(html.contains("127.0.0.1"));
            assert!(html.contains("<button"), "templates expose embedded actions");
        }
        let csv = fs::read_to_string(create_workbench(&base, WorkbenchTemplate::CsvTable).unwrap()).unwrap();
        assert!(csv.contains("id=\"export\"") && csv.contains("id=\"demo\""));
        let board = fs::read_to_string(create_workbench(&base, WorkbenchTemplate::TaskBoard).unwrap()).unwrap();
        assert!(board.contains("id=\"export\"") && board.contains("id=\"clean\""));
        assert!(scan_workbenches(&base).len() >= WorkbenchTemplate::ALL.len());
        fs::remove_dir_all(&base).ok();
    }
}
