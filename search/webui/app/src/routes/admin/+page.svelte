<script lang="ts">
  import { onMount } from 'svelte';
  import { resolve } from '$app/paths';
  import { apiFetch, fetchConfig, type AppConfig } from '#lib/api.js';
  import { redirectToAuth } from '#lib/auth-navigation.js';
  import { toast } from '@nogon/components/ui/sonner';
  import {
    Database,
    FileText,
    Link2,
    LoaderCircle,
    LogIn,
    Plus,
    RefreshCw,
    Shield,
    Trash2,
    Users,
  } from '@lucide/svelte';

  interface DocRow {
    id?: string;
    url?: string;
    title?: string;
    text?: string;
    label?: string;
    domain?: string;
    user_id?: number;
    updated?: number;
    added?: number;
  }

  interface UserRow {
    id: number;
    username: string;
    is_admin: boolean;
    created_at?: number;
  }

  let cfg = $state<AppConfig | null>(null);
  let loading = $state(true);
  let stats = $state<{ doc_count?: number; file_count?: number; rule_count?: number; alias_count?: number }>({});
  let docs = $state<DocRow[]>([]);
  let users = $state<UserRow[]>([]);
  let filter = $state('');
  let loadingDocs = $state(false);

  let url = $state('');
  let title = $state('');
  let text = $state('');
  let label = $state('');
  let language = $state('');
  let submitting = $state(false);
  let bulk = $state('');
  let importing = $state(false);

  let newUser = $state('');
  let newPass = $state('');
  let newAdmin = $state(false);

  const isAdmin = $derived(!!cfg && cfg.authenticated && cfg.canConfigure);
  const ssoEnabled = $derived(!!cfg?.sso_enabled);

  onMount(() => {
    void init();
  });

  async function init() {
    loading = true;
    try {
      cfg = await fetchConfig({ fresh: true });
    } catch {
      cfg = null;
    }
    loading = false;
    if (cfg && cfg.authenticated && cfg.canConfigure) {
      await Promise.all([loadStats(), loadDocs(), loadUsers()]);
    }
  }

  function startSsoLogin() {
    if (!cfg?.sso_login_url) return;
    const back = `${window.location.origin}${resolve('/')}sso?from=${encodeURIComponent('/admin')}`;
    window.location.href = `${cfg.sso_login_url}?redirect=${encodeURIComponent(back)}`;
  }

  async function loadStats() {
    try {
      const res = await apiFetch('/stats');
      if (res.ok) stats = await res.json();
    } catch {
      /* ignore */
    }
  }

  async function loadDocs() {
    loadingDocs = true;
    try {
      const q = filter.trim();
      const query = JSON.stringify({ text: q || '*', limit: 50 });
      const res = await fetch(`${resolve('/')}search?format=json&query=${encodeURIComponent(query)}`, {
        credentials: 'include',
        headers: { Accept: 'application/json' },
      });
      if (res.ok) {
        const data = await res.json();
        let rows: DocRow[] = (data.documents || []).filter((d: DocRow) => Number(d.user_id) === 0);
        if (q) {
          const needle = q.toLowerCase();
          rows = rows.filter((d) =>
            [d.title, d.url, d.label, d.text].some((v) => String(v || '').toLowerCase().includes(needle)),
          );
        }
        docs = rows;
      }
    } catch (e) {
      toast.error('加载公开语料失败：' + (e instanceof Error ? e.message : String(e)));
    } finally {
      loadingDocs = false;
    }
  }

  async function loadUsers() {
    try {
      const res = await apiFetch('/users');
      if (res.ok) {
        const data = await res.json();
        users = data.users || [];
      }
    } catch {
      /* ignore */
    }
  }

  async function addPublicDoc(e: Event) {
    e.preventDefault();
    if (submitting || !url.trim()) return;
    submitting = true;
    try {
      const payload: Record<string, string> = {
        url: url.trim(),
        title: title.trim(),
        text: text.trim(),
        label: label.trim(),
      };
      if (language.trim()) payload.language_override = language.trim();
      const res = await apiFetch('/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Nogon-Public': 'true' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      toast.success('已加入公开索引');
      url = '';
      title = '';
      text = '';
      label = '';
      language = '';
      await Promise.all([loadStats(), loadDocs()]);
    } catch (err) {
      toast.error('添加失败：' + (err instanceof Error ? err.message : String(err)));
    } finally {
      submitting = false;
    }
  }

  async function importBulk() {
    const lines = bulk
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    if (!lines.length) return toast.error('请先输入要导入的内容');
    importing = true;
    let ok = 0;
    let fail = 0;
    for (const line of lines) {
      const [u, t = '', ...rest] = line.split('|').map((s) => s.trim());
      if (!u) {
        fail++;
        continue;
      }
      try {
        const res = await apiFetch('/add', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Nogon-Public': 'true' },
          body: JSON.stringify({ url: u, title: t, text: rest.join(' | ') }),
        });
        if (res.ok) ok++;
        else fail++;
      } catch {
        fail++;
      }
    }
    importing = false;
    bulk = '';
    toast.success(`批量导入完成：成功 ${ok} 条，失败 ${fail} 条`);
    await Promise.all([loadStats(), loadDocs()]);
  }

  async function deleteDoc(doc: DocRow) {
    if (!doc.id) return;
    if (!confirm(`确定从公开索引中删除：${doc.title || doc.url}？`)) return;
    try {
      const dry = await apiFetch('/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: `id:${doc.id}`, dry_run: true }),
      });
      const dryData = await dry.json();
      if (!dryData.matched) return toast.error('未找到匹配文档');
      const res = await apiFetch('/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: `id:${doc.id}` }),
      });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      const data = await res.json();
      toast.success(`已从公开索引删除 ${data.deleted ?? 1} 条`);
      await Promise.all([loadStats(), loadDocs()]);
    } catch (err) {
      toast.error('删除失败：' + (err instanceof Error ? err.message : String(err)));
    }
  }

  async function createUser(e: Event) {
    e.preventDefault();
    if (!newUser.trim() || !newPass) return;
    try {
      const res = await apiFetch('/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: newUser.trim(),
          password: newPass,
          is_admin: newAdmin,
        }),
      });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      toast.success('用户已创建');
      newUser = '';
      newPass = '';
      newAdmin = false;
      await loadUsers();
    } catch (err) {
      toast.error('创建失败：' + (err instanceof Error ? err.message : String(err)));
    }
  }

  function fmtDate(ts?: number) {
    if (!ts) return '';
    const d = new Date(ts < 1e12 ? ts * 1000 : ts);
    return isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10);
  }

  const inputCls =
    'border-border-brand bg-card-surface text-text-brand placeholder:text-text-brand-muted focus:border-nogon-indigo focus:ring-nogon-indigo/20 w-full rounded-lg border px-3 py-2 text-sm outline-none focus:ring-2';
  const labelCls = 'text-text-brand-secondary mb-1 block text-xs font-semibold';
  const cardCls = 'border-border-brand bg-card-surface rounded-2xl border p-5';
  const btnPrimary =
    'bg-nogon-indigo hover:bg-nogon-indigo/90 inline-flex shrink-0 items-center justify-center gap-1.5 rounded-lg px-4 py-2 text-sm font-semibold whitespace-nowrap text-white transition-colors disabled:opacity-60';
  const btnGhost =
    'border-border-brand text-text-brand-secondary hover:text-text-brand hover:border-nogon-indigo inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors';
</script>

<svelte:head>
  <title>公开索引管理 - AgenticOS Search</title>
</svelte:head>

<div class="bg-page-bg h-full overflow-y-auto">
  <div class="mx-auto w-full max-w-5xl px-4 py-8 md:px-8">
    <div class="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="font-outfit text-text-brand m-0 text-2xl font-extrabold tracking-tight md:text-3xl">
          公开索引管理
        </h1>
        <p class="text-text-brand-secondary mt-1 mb-0 text-sm">
          维护面向所有访客的公开语料（user_id = 0），与用户私有索引严格隔离
        </p>
      </div>
      {#if isAdmin}
        <span
          class="border-border-brand bg-muted-surface text-text-brand inline-flex items-center gap-2 rounded-full border py-1 pr-3 pl-1 text-xs font-semibold"
        >
          <span
            class="bg-nogon-indigo/12 text-nogon-indigo inline-grid size-6 place-items-center rounded-full text-[11px] font-bold"
          >
            {(cfg?.sso_user || cfg?.username || 'A').slice(0, 1).toUpperCase()}
          </span>
          {cfg?.sso_user ? `AgenticOS · ${cfg.sso_user}` : cfg?.username}
        </span>
      {/if}
    </div>

    {#if loading}
      <div class="{cardCls} text-text-brand-secondary flex items-center gap-2 text-sm">
        <LoaderCircle class="size-4 animate-spin" /> 正在加载…
      </div>
    {:else if !isAdmin}
      <div class="{cardCls} mx-auto max-w-md text-center">
        <img src={resolve('/') + 'logo-animated.svg'} alt="" class="mx-auto mb-4 h-20 w-20" />
        <h2 class="font-outfit text-text-brand m-0 text-xl font-bold">需要管理员权限</h2>
        <p class="text-text-brand-secondary mt-2 mb-5 text-sm">
          {#if ssoEnabled}
            使用 AgenticOS 账号单点登录；管理员身份由 AgenticOS 平台授权。
          {:else}
            请先登录管理员账号后再管理公开索引。
          {/if}
        </p>
        <div class="flex flex-wrap justify-center gap-2">
          {#if ssoEnabled}
            <button type="button" class={btnPrimary} onclick={startSsoLogin}>
              <LogIn class="size-4 shrink-0" /><span>使用 AgenticOS 账号登录</span>
            </button>
          {:else}
            <button type="button" class={btnPrimary} onclick={() => redirectToAuth()}>
              <LogIn class="size-4 shrink-0" /><span>去登录</span>
            </button>
          {/if}
          <a href={resolve('/')} class={btnGhost}>返回搜索</a>
        </div>
      </div>
    {:else}
      <div class="mb-5 grid grid-cols-2 gap-3 md:grid-cols-4">
        {#each [
          { label: '可见索引文档', value: stats.doc_count ?? 0, icon: Database },
          { label: '本地文件索引', value: stats.file_count ?? 0, icon: FileText },
          { label: '索引规则数', value: stats.rule_count ?? 0, icon: Shield },
          { label: '别名规则数', value: stats.alias_count ?? 0, icon: Link2 },
        ] as item (item.label)}
          <div class="{cardCls} p-4">
            <div class="text-text-brand-secondary flex items-center gap-1.5 text-xs font-semibold">
              <item.icon class="size-3.5" /> {item.label}
            </div>
            <div class="font-outfit text-text-brand mt-1 text-2xl font-extrabold tabular-nums">
              {Number(item.value).toLocaleString()}
            </div>
          </div>
        {/each}
      </div>

      <div class="mb-5 grid gap-5 lg:grid-cols-2">
        <form class="{cardCls}" onsubmit={addPublicDoc}>
          <h2 class="font-outfit text-text-brand m-0 text-base font-bold">新增 / 更新公开语料</h2>
          <p class="text-text-brand-secondary mt-1 mb-4 text-xs">
            写入公开基线索引（X-Nogon-Public: true）；同 URL 重复提交会自动更新。
          </p>
          <div class="mb-3 grid gap-3 sm:grid-cols-2">
            <div>
              <label class={labelCls} for="docUrl">文档 URL *</label>
              <input id="docUrl" class={inputCls} bind:value={url} required placeholder="https://example.com/article" />
            </div>
            <div>
              <label class={labelCls} for="docTitle">标题</label>
              <input id="docTitle" class={inputCls} bind:value={title} placeholder="留空则自动从页面提取" />
            </div>
          </div>
          <div class="mb-3">
            <label class={labelCls} for="docText">公开正文 / 摘要（可选）</label>
            <textarea id="docText" class="{inputCls} min-h-24 resize-y" bind:value={text} placeholder="输入要被检索的正文内容…"></textarea>
          </div>
          <div class="mb-4 grid gap-3 sm:grid-cols-2">
            <div>
              <label class={labelCls} for="docLabel">标签（可选）</label>
              <input id="docLabel" class={inputCls} bind:value={label} placeholder="如：官方文档" />
            </div>
            <div>
              <label class={labelCls} for="docLang">语言覆盖（可选）</label>
              <input id="docLang" class={inputCls} bind:value={language} placeholder="如：zh / en" />
            </div>
          </div>
          <button type="submit" class={btnPrimary} disabled={submitting}>
            {#if submitting}<LoaderCircle class="size-4 animate-spin" />{:else}<Plus class="size-4" />{/if}
            加入公开索引
          </button>
        </form>

        <div class={cardCls}>
          <h2 class="font-outfit text-text-brand m-0 text-base font-bold">批量导入</h2>
          <p class="text-text-brand-secondary mt-1 mb-4 text-xs">
            每行一条，格式：URL | 标题 | 正文（后两段可省略）。
          </p>
          <textarea
            class="{inputCls} mb-4 min-h-36 resize-y"
            bind:value={bulk}
            placeholder="https://example.com/a | 示例标题 | 示例正文"
          ></textarea>
          <button type="button" class={btnGhost} onclick={importBulk} disabled={importing}>
            {#if importing}<LoaderCircle class="size-4 animate-spin" />{/if}
            批量导入
          </button>
        </div>
      </div>

      <div class="{cardCls} mb-5">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 class="font-outfit text-text-brand m-0 text-base font-bold">公开索引条目</h2>
            <p class="text-text-brand-secondary mt-1 mb-0 text-xs">
              删除前会先做匹配预览，确认后仅删除命中的文档。
            </p>
          </div>
          <div class="flex items-center gap-2">
            <input
              class="{inputCls} w-56"
              bind:value={filter}
              placeholder="筛选标题、URL 或标签…"
              onkeydown={(e) => {
                if (e.key === 'Enter') void loadDocs();
              }}
            />
            <button type="button" class={btnGhost} onclick={() => void loadDocs()}>
              <RefreshCw class="size-3.5" /> 刷新
            </button>
          </div>
        </div>
        {#if loadingDocs}
          <div class="text-text-brand-secondary flex items-center gap-2 py-6 text-sm">
            <LoaderCircle class="size-4 animate-spin" /> 正在加载公开语料…
          </div>
        {:else if !docs.length}
          <div class="text-text-brand-secondary py-8 text-center text-sm">暂无公开语料，可在上方添加</div>
        {:else}
          {#each docs as doc (doc.id)}
            <div class="border-border-brand flex items-start justify-between gap-4 border-b py-3 last:border-b-0">
              <div class="min-w-0 flex-1">
                <div class="text-text-brand truncate text-sm font-semibold">{doc.title || doc.url}</div>
                <div class="text-text-brand-secondary mt-1 flex flex-wrap items-center gap-2 text-xs">
                  <span class="bg-nogon-indigo/10 text-nogon-indigo rounded-full px-2 py-0.5 text-[11px] font-semibold">公开</span>
                  <span class="font-fira truncate">{doc.url}</span>
                  {#if doc.label}<span class="border-border-brand rounded-full border px-2 py-0.5">{doc.label}</span>{/if}
                  {#if fmtDate(doc.updated || doc.added)}<span>{fmtDate(doc.updated || doc.added)}</span>{/if}
                </div>
              </div>
              <div class="flex shrink-0 items-center gap-1.5">
                {#if doc.url}
                  <a class={btnGhost} href={doc.url} target="_blank" rel="noopener noreferrer">访问</a>
                {/if}
                <button
                  type="button"
                  class="border-border-brand text-destructive hover:bg-destructive/8 inline-flex items-center gap-1 rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors"
                  onclick={() => void deleteDoc(doc)}
                >
                  <Trash2 class="size-3.5" /> 删除
                </button>
              </div>
            </div>
          {/each}
        {/if}
      </div>

      <div class={cardCls}>
        <div class="mb-3 flex items-center gap-2">
          <Users class="text-text-brand-secondary size-4" />
          <h2 class="font-outfit text-text-brand m-0 text-base font-bold">用户与权限</h2>
        </div>
        <div class="mb-4">
          {#each users as u (u.id)}
            <div class="border-border-brand flex items-center justify-between gap-3 border-b py-2.5 text-sm last:border-b-0">
              <span class="text-text-brand font-medium">{u.username}</span>
              <span class="flex items-center gap-2 text-xs">
                {#if u.is_admin}
                  <span class="bg-nogon-indigo/10 text-nogon-indigo rounded-full px-2 py-0.5 font-semibold">管理员</span>
                {:else}
                  <span class="bg-muted-surface text-text-brand-secondary rounded-full px-2 py-0.5">普通用户</span>
                {/if}
                <span class="text-text-brand-muted">ID {u.id}</span>
              </span>
            </div>
          {:else}
            <div class="text-text-brand-secondary py-2 text-sm">暂无用户</div>
          {/each}
        </div>
        <form class="grid gap-3 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-end" onsubmit={createUser}>
          <div>
            <label class={labelCls} for="newUser">用户名</label>
            <input id="newUser" class={inputCls} bind:value={newUser} required />
          </div>
          <div>
            <label class={labelCls} for="newPass">密码</label>
            <input id="newPass" type="password" class={inputCls} bind:value={newPass} required />
          </div>
          <label class="text-text-brand-secondary flex items-center gap-1.5 pb-2 text-xs">
            <input type="checkbox" bind:checked={newAdmin} /> 设为管理员
          </label>
          <button type="submit" class={btnPrimary}>创建用户</button>
        </form>
      </div>
    {/if}
  </div>
</div>
