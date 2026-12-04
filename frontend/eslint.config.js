import js from '@eslint/js';
import tseslint from 'typescript-eslint';
import reactHooks from 'eslint-plugin-react-hooks';

/**
 * 本地规则：`<img>` 必须有 `alt`（§5.5）。
 *
 * 为什么不用 `eslint-plugin-jsx-a11y`：那个包为了覆盖全部 a11y 规则会拉进
 * 一批依赖，而我们只需要这一条。自写规则零依赖、行为可读、可随项目约定调整
 * （例如允许 `alt=""` 表示装饰图 —— 那正是 a11y 规范要求的写法）。
 *
 * 装饰图必须写 `alt=""` 而不是省略 alt：省略会让读屏念出文件名。
 */
const requireImgAlt = {
  meta: {
    type: 'problem',
    docs: { description: '要求 <img> 必须有 alt 属性（装饰图写 alt=""）' },
    schema: [],
    messages: {
      missing: '<img> 必须有 alt 属性（纯装饰图写 alt=""，不要省略）',
    },
  },
  create(context) {
    return {
      JSXOpeningElement(node) {
        if (node.name?.name !== 'img') return;
        const hasAlt = node.attributes.some(
          (a) => a.type === 'JSXAttribute' && a.name?.name === 'alt',
        );
        // 展开属性（{...props}）无法静态判断，放行 —— 误报比漏报更烦人
        const hasSpread = node.attributes.some((a) => a.type === 'JSXSpreadAttribute');
        if (!hasAlt && !hasSpread) {
          context.report({ node, messageId: 'missing' });
        }
      },
    };
  },
};

export default tseslint.config(
  {
    // 构建产物、配置文件不参与 lint（vite.config.ts 历史包袱较多，放宽）
    ignores: ['dist', 'node_modules', 'coverage', 'scripts', '*.config.js', '*.config.ts'],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['src/**/*.{ts,tsx}'],
    plugins: {
      'react-hooks': reactHooks,
      local: { rules: { 'require-img-alt': requireImgAlt } },
    },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      'local/require-img-alt': 'error',
      // 项目内 any 使用广泛，先降为 warning（零 error 目标）
      '@typescript-eslint/no-explicit-any': 'warn',
      '@typescript-eslint/no-empty-object-type': 'warn',
      '@typescript-eslint/no-unused-vars': ['warn', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
    },
  },
);
