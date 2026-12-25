import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import legacy from '@vitejs/plugin-legacy';
import path from 'path';
import { defineConfig, loadEnv } from 'vite';

// 手工分包表。
//
// **vite 8 换成了 rolldown 引擎**：`output.manualChunks` 只接受函数形式，
// 原来那种 `{ 'react-core': ['react', ...] }` 对象式会直接抛
// `TypeError: manualChunks is not a function` 让构建失败。
//
// 对象式还会自动把「仅被该 chunk 使用」的传递依赖一起吸进去，函数式不会 ——
// 所以 scheduler / zrender / prismjs 这类必须显式列全，否则会散出一批小 chunk。
const CHUNK_GROUPS: ReadonlyArray<readonly [string, readonly string[]]> = [
  ['react-core', ['react', 'react-dom', 'scheduler', 'react-router-dom']],
  ['motion-vendor', ['motion', 'framer-motion', 'motion-dom', 'motion-utils']],
  // mermaid 不在此列出 —— 它仅被动态 import（ChatMessageSubComponents 的
  // import('mermaid')），列进来会废掉懒加载语义、打进首屏。
  ['markdown-vendor', [
    'react-markdown',
    'remark-gfm',
    'remark-math',
    'rehype-katex',
    'katex',
    'react-syntax-highlighter',
  ]],
  // lucide-react 被聊天组件直接静态 import，放进 admin-vendor 会让聊天页
  // 加载 recharts；不列它，跟随使用方 chunk 拆分。
  ['admin-vendor', ['recharts']],
  // echarts 仅被动态 import（import('echarts')），但实测会被并入首屏 entry，
  // 显式独立成 chunk 保证懒加载；zrender 是它唯一的依赖，一起收进来。
  ['echarts-vendor', ['echarts', 'zrender']],
];

function manualChunks(id: string): string | undefined {
  if (!id.includes('node_modules')) return undefined;
  const normalized = id.replace(/\\/g, '/');
  for (const [chunkName, packages] of CHUNK_GROUPS) {
    for (const pkg of packages) {
      if (normalized.includes(`/node_modules/${pkg}/`)) return chunkName;
    }
  }
  return undefined;
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '');
  const apiProxyTarget = env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8001';

  return {
    plugins: [
      react(),
      tailwindcss(),
      // 低版本浏览器兼容（Chrome 85+，CSS 目标同步收紧）
      // 生成降级 bundle + 自动 polyfill
      legacy({
        targets: ['Chrome >= 85', 'Edge >= 85', 'Firefox >= 78', 'Safari >= 13'],
        additionalLegacyPolyfills: ['regenerator-runtime/runtime'],
        modernPolyfills: true,
        renderLegacyChunks: true,
      }),
    ],
    resolve: {
      alias: {
        // vite 8 的 configLoader: 'native' 计划成为默认，那时 __dirname 不可用
        // （构建会告警）。import.meta.dirname 是等价且前向兼容的写法。
        '@': path.resolve(import.meta.dirname, 'src'),
      },
    },
    server: {
      port: 3001,
      proxy: {
        '/api': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        // 已部署站点与构建产物由后端 StaticFiles 挂载（app/main.py）。
        // 生产环境走 nginx 的 location /sites/；开发环境不转发的话，
        // /sites/xxx 会被 Vite 的 SPA fallback 吞掉、返回 AgenticOS 自己的
        // index.html，管理员点「访问」看起来就像"部署没有任何变化"。
        '/sites': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        '/preview': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        // AgenticOS Search 搜索门户（独立 Go 服务 :4433）挂在同源 /psearch 子路径下，
        // 服务端 server.base_url 已带 /psearch 前缀，这里原样转发（含 WebSocket）。
        '/psearch': {
          target: 'http://127.0.0.1:4433',
          changeOrigin: true,
          ws: true,
        },
      },
      hmr: process.env.DISABLE_HMR !== 'true',
    },
    build: {
      // CSS 降级目标，确保低版本浏览器能解析
      cssTarget: 'chrome85',
      rollupOptions: {
        output: {
          manualChunks,
        },
      },
    },
  };
});
