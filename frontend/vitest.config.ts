import { defineConfig } from 'vitest/config';
import { fileURLToPath } from 'node:url';

export default defineConfig({
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
    // jsdom 缺 CSSStyleSheet.replaceSync / ResizeObserver，
    // A2UI 的 lit 组件挂载时会用到 —— 不补齐会让用例挂上未捕获异常
    setupFiles: ['./src/test/setup.ts'],
    // A2UI 会注册自定义元素并注入全局样式。vitest 4 起
    // `poolOptions.threads.singleThread` 被移除；实测**不需要**串行 ——
    // isolate 默认按文件重建环境，自定义元素不会跨文件串味，
    // 并行 65 个 worker 跑 399 条只用 18s，串行要 72s。
    // （注意 vitest 5 会**静默忽略**未知的 poolOptions，别指望它降级成串行。）
  },
});
