<script lang="ts">
  import { page } from '$app/state';
  import { asset, resolve } from '$app/paths';
  import { Button } from '@nogon/components/ui/button';
  import * as DropdownMenu from '@nogon/components/ui/dropdown-menu';
  import { Database, ExternalLink, Keyboard, LogIn, LogOut, Menu, UserRound } from '@lucide/svelte';
  import type { AppConfig } from '#lib/api.js';
  import { redirectToAuth } from '#lib/auth-navigation.js';
  import { showHelp } from '#lib/stores.js';
  import ThemeMenu from './ThemeMenu.svelte';
  import PreferenceStatus from './PreferenceStatus.svelte';

  let { config, onLogout }: { config: AppConfig | null; onLogout: () => void } = $props();
  let menuOpen = $state(false);

  const navItems = $derived([
    { label: '搜索', href: './', match: '/' },
    ...(config?.public && !config?.canWrite
      ? []
      : [
          { label: '历史', href: 'history', match: '/history' },
          { label: '添加', href: 'add', match: '/add' },
        ]),
    { label: '公开语料', href: 'admin', match: '/admin' },
    { label: '安装扩展', href: 'install', match: '/install' },
  ]);

  const menuItems = $derived([
    { label: '个人偏好', href: 'preferences' },
    ...(config?.canConfigure ? [{ label: '实例设置', href: 'settings' }] : []),
    { label: '帮助', href: 'help' },
    { label: 'API 文档', href: 'api-docs' },
    { label: '关于', href: 'about' },
    { label: 'GitHub', href: 'https://github.com/asciimoo/nogon/', external: true },
  ]);

  const showLogin = $derived(
    !!config &&
      !config.authenticated &&
      (config.authMode === 'user' || config.authMode === 'token'),
  );
  const showLogout = $derived(
    !!config && config.authenticated && (config.authMode === 'user' || config.authMode === 'token'),
  );
  const appTitle = $derived(config?.title ?? 'AgenticOS Search');
  const ssoUserLabel = $derived(
    config?.sso_user ? `AgenticOS · ${config.sso_user}` : (config?.username ?? ''),
  );

  function startSsoLogin() {
    if (!config?.sso_login_url) return;
    const back = `${window.location.origin}${window.location.pathname.replace(/[^/]*$/, '')}sso?from=${encodeURIComponent(window.location.pathname + window.location.search)}`;
    window.location.href = `${config.sso_login_url}?redirect=${encodeURIComponent(back)}`;
  }

  const menuItem =
    'font-inter text-text-brand-muted data-[highlighted]:bg-muted-surface data-[highlighted]:text-text-brand cursor-pointer rounded-md px-3 py-2 text-sm';
</script>

<header
  class="bg-card-surface border-border-brand sticky top-0 z-50 flex h-14 shrink-0 items-center gap-3 border-b px-3 md:h-16 md:gap-6 md:px-8"
>
  <a
    data-sveltekit-reload
    href="./"
    class="group flex min-w-0 shrink-0 items-center gap-2.5 no-underline"
  >
    <img src={asset('logo-mark.svg')} alt={`${appTitle} logo`} class="h-9 w-9 md:h-10 md:w-10 dark:hidden" />
    <img src={asset('logo-mark-dark.svg')} alt="" class="hidden h-9 w-9 md:h-10 md:w-10 dark:block" />
    <span class="font-outfit text-text-brand truncate text-[17px] font-bold tracking-tight">
      AgenticOS <span class="text-nogon-indigo">Search</span>
    </span>
  </a>

  <nav class="hidden items-center gap-1 sm:flex" aria-label="主导航">
    {#each navItems as item (item.href)}
      {@const active = page.route.id === item.match}
      <a
        href={item.href}
        class="rounded-lg px-3 py-1.5 text-sm font-medium no-underline transition-colors {active
          ? 'text-nogon-indigo bg-nogon-indigo/10'
          : 'text-text-brand-muted hover:bg-muted-surface hover:text-text-brand'}"
        aria-current={active ? 'page' : undefined}
      >
        {item.label}
      </a>
    {/each}
  </nav>

  <div class="flex flex-1 items-center justify-end gap-1.5">
    {#if page.route.id === '/'}
      <Button
        variant="ghost"
        size="icon"
        class="text-text-brand-muted hover:text-text-brand hidden size-9 sm:inline-flex"
        title="键盘快捷键"
        aria-label="键盘快捷键"
        onclick={() => ($showHelp = !$showHelp)}
      >
        <Keyboard class="size-[18px]" />
      </Button>
    {/if}

    {#if showLogin}
      <button
        type="button"
        class="bg-nogon-indigo hover:bg-nogon-indigo/90 inline-flex h-9 items-center gap-1.5 rounded-lg px-3.5 text-sm font-semibold text-white transition-colors"
        onclick={() => (config?.sso_enabled ? startSsoLogin() : redirectToAuth())}
      >
        <LogIn class="size-4" />
        <span class="hidden sm:inline">{config?.sso_enabled ? '使用 AgenticOS 账号登录' : '登录'}</span>
        <span class="sm:hidden">登录</span>
      </button>
    {/if}

    {#if showLogout}
      <span
        class="border-border-brand bg-muted-surface text-text-brand hidden items-center gap-2 rounded-full border py-1 pr-3 pl-1 text-xs font-semibold sm:inline-flex"
      >
        <span
          class="bg-nogon-indigo/12 text-nogon-indigo inline-grid size-6 place-items-center rounded-full text-[11px] font-bold"
        >
          {ssoUserLabel.slice(0, 1).toUpperCase() || 'U'}
        </span>
        <span class="max-w-32 truncate">{ssoUserLabel}</span>
      </span>
    {/if}

    <DropdownMenu.Root bind:open={menuOpen}>
      <DropdownMenu.Trigger>
        {#snippet child({ props })}
          <Button
            {...props}
            variant="ghost"
            size="icon"
            class="text-text-brand-muted hover:text-text-brand hover:bg-muted-surface size-9 shrink-0 rounded-lg"
            title="打开菜单"
            aria-label="打开菜单"
          >
            <Menu class="size-5" />
          </Button>
        {/snippet}
      </DropdownMenu.Trigger>

      <DropdownMenu.Content
        align="end"
        sideOffset={8}
        class="border-border-brand bg-card-surface w-60 rounded-xl border p-1.5 shadow-lg"
      >
        {#each menuItems as item (item.href)}
          {@const active = !item.external && page.route.id === `/${item.href}`}
          <DropdownMenu.Item class={menuItem}>
            {#snippet child({ props })}
              <a
                {...props}
                aria-current={active ? 'page' : undefined}
                href={item.href}
                target={item.external ? '_blank' : undefined}
                rel={item.external ? 'noopener' : undefined}
              >
                {item.label}
                {#if item.external}<ExternalLink class="ml-auto size-3.5" />{/if}
              </a>
            {/snippet}
          </DropdownMenu.Item>
        {/each}

        <DropdownMenu.Separator class="bg-border-brand my-1.5" />
        <ThemeMenu />
        <DropdownMenu.Separator class="bg-border-brand my-1.5" />

        <DropdownMenu.Item
          class={menuItem}
          onSelect={() => (window.location.href = resolve('admin'))}
        >
          <Database class="size-4" />
          公开语料管理
        </DropdownMenu.Item>
        {#if showLogout}
          <DropdownMenu.Item class={menuItem} onSelect={() => onLogout()}>
            <LogOut class="size-4" />
            {ssoUserLabel ? `退出（${ssoUserLabel}）` : '退出登录'}
          </DropdownMenu.Item>
        {:else if showLogin}
          <DropdownMenu.Item
            class={menuItem}
            onSelect={() => (config?.sso_enabled ? startSsoLogin() : redirectToAuth())}
          >
            <LogIn class="size-4" />
            登录
          </DropdownMenu.Item>
        {:else if config?.authMode === 'user' && config?.authenticated}
          <DropdownMenu.Item
            class={menuItem}
            onSelect={() => (window.location.href = resolve('profile'))}
          >
            <UserRound class="size-4" />
            个人资料
          </DropdownMenu.Item>
        {/if}
      </DropdownMenu.Content>
    </DropdownMenu.Root>
  </div>
</header>

{#if !menuOpen && page.route.id !== '/preferences'}
  <PreferenceStatus preferenceKey="theme" />
{/if}
