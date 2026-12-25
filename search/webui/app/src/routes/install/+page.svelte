<script lang="ts">
  import { onMount } from 'svelte';
  import { resolve } from '$app/paths';
  import { CheckCircle2, Download, Globe, Monitor, Puzzle } from '@lucide/svelte';

  let installed = $state(false);
  let origin = $state('');
  let serverUrl = $state('');

  onMount(() => {
    origin = window.location.origin;
    serverUrl = `${window.location.origin}${resolve('/')}`.replace(/\/$/, '');
    const check = () => {
      installed = document.documentElement.dataset.aosExt === '1';
    };
    check();
    const timer = setInterval(check, 1500);
    return () => clearInterval(timer);
  });

  const steps = [
    '下载对应浏览器的扩展包并解压到任意文件夹',
    'Chrome / Edge 打开 chrome://extensions（Firefox 打开 about:debugging#/runtime/this-firefox）',
    '打开「开发者模式」，点击「加载已解压的扩展程序」，选择解压后的文件夹',
    '打开扩展的「选项」，Server URL 填下面这个地址并保存',
    '之后正常浏览网页，扩展会自动把页面保存进你的个人搜索索引',
  ];
</script>

<svelte:head>
  <title>安装浏览器扩展 - AgenticOS Search</title>
</svelte:head>

<div class="bg-page-bg h-full overflow-y-auto">
  <div class="mx-auto w-full max-w-3xl px-4 py-10 md:px-8">
    <div class="mb-6 flex items-center gap-3">
      <span class="bg-nogon-indigo/10 text-nogon-indigo grid size-11 place-items-center rounded-xl">
        <Puzzle class="size-6" />
      </span>
      <div>
        <h1 class="font-outfit text-text-brand m-0 text-2xl font-extrabold tracking-tight md:text-3xl">
          安装浏览器扩展
        </h1>
        <p class="text-text-brand-secondary mt-1 mb-0 text-sm">
          扩展会把你访问的网页自动保存到自己的个人搜索索引，桌面端 AI 的「个人搜索」才能搜到它们。
        </p>
      </div>
    </div>

    {#if installed}
      <div class="border-nogon-teal/40 bg-nogon-teal/10 text-nogon-teal mb-6 flex items-center gap-2 rounded-xl border px-4 py-3 text-sm font-semibold">
        <CheckCircle2 class="size-4 shrink-0" /> 已检测到扩展在运行，无需重复安装
      </div>
    {/if}

    <div class="border-border-brand bg-card-surface mb-5 rounded-2xl border p-6">
      <h2 class="font-outfit text-text-brand m-0 text-base font-bold">1. 下载扩展</h2>
      <p class="text-text-brand-secondary mt-1 mb-4 text-xs">按你用的浏览器下载，解压后加载已解压的扩展程序。</p>
      <div class="flex flex-wrap gap-3">
        <a
          href={`${resolve('/')}ext/agenticos-search-ext-chrome.zip`}
          class="bg-nogon-indigo hover:bg-nogon-indigo/90 inline-flex items-center gap-2 rounded-lg px-4 py-2.5 text-sm font-semibold text-white no-underline"
        >
          <Monitor class="size-4" /> Chrome / Edge 版
          <Download class="size-4" />
        </a>
        <a
          href={`${resolve('/')}ext/agenticos-search-ext-firefox.zip`}
          class="border-border-brand text-text-brand hover:border-nogon-indigo inline-flex items-center gap-2 rounded-lg border px-4 py-2.5 text-sm font-semibold no-underline"
        >
          <Globe class="size-4" /> Firefox 版
          <Download class="size-4" />
        </a>
      </div>
    </div>

    <div class="border-border-brand bg-card-surface mb-5 rounded-2xl border p-6">
      <h2 class="font-outfit text-text-brand m-0 text-base font-bold">2. 安装步骤</h2>
      <ol class="text-text-brand-secondary mt-3 mb-0 list-decimal space-y-2 pl-5 text-sm">
        {#each steps as step, i (i)}
          <li>{step}</li>
        {/each}
      </ol>
      <div class="bg-muted-surface mt-4 rounded-xl px-4 py-3">
        <div class="text-text-brand-secondary text-xs">Server URL（复制到扩展选项里）</div>
        <code class="font-fira text-text-brand mt-1 block text-sm break-all">{serverUrl || '…'}</code>
      </div>
    </div>

    <p class="text-text-brand-muted text-xs">
      当前服务地址：<span class="font-fira">{origin || '…'}</span> · 扩展不会上传浏览记录到第三方，只写入你自己的个人索引。
    </p>
  </div>
</div>
