<script lang="ts">
  import { onMount } from 'svelte';
  import { resolve } from '$app/paths';
  import { ssoLogin, resetConfig } from '#lib/api.js';
  import { toast } from '@nogon/components/ui/sonner';
  import { LoaderCircle, LogIn } from '@lucide/svelte';

  let error = $state('');
  let working = $state(true);

  onMount(() => {
    void run();
  });

  async function run() {
    const params = new URLSearchParams(window.location.search);
    const rawFrom = params.get('from') || '';
    const from = rawFrom.startsWith('/') && !rawFrom.startsWith('//') ? rawFrom : resolve('/');
    let token = params.get('token') || '';
    if (!token) {
      try {
        token = localStorage.getItem('auth_token') || '';
      } catch {
        /* storage unavailable */
      }
    }
    if (!token) {
      working = false;
      error = '没有找到 AgenticOS 登录凭证，请先登录 AgenticOS 后再试。';
      return;
    }
    try {
      await ssoLogin(token);
      resetConfig();
      toast.success('已通过 AgenticOS 账号登录');
      window.location.href = from;
    } catch (e) {
      working = false;
      error = 'AgenticOS 单点登录失败：' + (e instanceof Error ? e.message : String(e));
    }
  }
</script>

<svelte:head>
  <title>AgenticOS 单点登录 - AgenticOS Search</title>
</svelte:head>

<div class="bg-page-bg flex h-full items-center justify-center p-4">
  <div class="border-border-brand bg-card-surface w-full max-w-md rounded-2xl border p-8 text-center">
    <img src={resolve('/') + 'logo-animated.svg'} alt="" class="mx-auto mb-4 h-20 w-20" />
    {#if working}
      <h1 class="font-outfit text-text-brand m-0 flex items-center justify-center gap-2 text-xl font-bold">
        <LoaderCircle class="size-5 animate-spin" /> 正在通过 AgenticOS 账号登录…
      </h1>
      <p class="text-text-brand-secondary mt-2 mb-0 text-sm">正在验证平台身份并建立搜索会话</p>
    {:else}
      <h1 class="font-outfit text-text-brand m-0 text-xl font-bold">单点登录未完成</h1>
      <p class="text-text-brand-secondary mt-2 mb-5 text-sm">{error}</p>
      <div class="flex flex-wrap justify-center gap-2">
        <a
          href={resolve('auth')}
          class="bg-nogon-indigo hover:bg-nogon-indigo/90 inline-flex items-center gap-1.5 rounded-lg px-4 py-2 text-sm font-semibold text-white no-underline"
        >
          <LogIn class="size-4" /> 使用本地账号登录
        </a>
        <a
          href={resolve('/')}
          class="border-border-brand text-text-brand-secondary hover:text-text-brand inline-flex items-center gap-1.5 rounded-lg border px-4 py-2 text-sm font-semibold no-underline"
        >
          返回搜索
        </a>
      </div>
    {/if}
  </div>
</div>
