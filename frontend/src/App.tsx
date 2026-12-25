import { Suspense, lazy, useEffect } from 'react';
import { BrowserRouter as Router, Routes, Route, useLocation, Link } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MotionConfig } from 'motion/react';
import { GlobalAnnouncementLayer } from './components/announcement/GlobalAnnouncementLayer';
import { FeedbackLauncher } from './components/feedback/FeedbackLauncher';
import { ProtectedRoute } from './components/auth/ProtectedRoute';
import { Toaster } from '@/components/shadcn/sonner';
import { ActivityHub } from '@/components/layout/ActivityHub';
import { ErrorBoundary } from './components/ui/ErrorBoundary';
import { AppShell } from './components/layout/AppShell';
import { DemoReelHost } from './components/layout/DemoReelHost';
import { fetchCurrentUser, isAuthenticated } from './services/authService';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
      staleTime: 30_000,
    },
  },
});

const Home = lazy(() => import('./pages/Home').then((module) => ({ default: module.Home })));
const Chat = lazy(() => import('./pages/Chat').then((module) => ({ default: module.Chat })));
const AgentStore = lazy(() => import('./pages/AgentStore').then((module) => ({ default: module.AgentStore })));
const AgentEditor = lazy(() => import('./pages/AgentEditor').then((module) => ({ default: module.AgentEditor })));
const Login = lazy(() => import('./pages/Login').then((module) => ({ default: module.Login })));
const DesktopAuthorize = lazy(() =>
  import('./pages/DesktopAuthorize').then((module) => ({ default: module.DesktopAuthorize })),
);
const Signup = lazy(() => import('./pages/Signup').then((module) => ({ default: module.Signup })));
const Gallery = lazy(() => import('./pages/Gallery').then((module) => ({ default: module.GalleryPage })));
const Knowledge = lazy(() => import('./pages/Knowledge').then((module) => ({ default: module.KnowledgePage })));
const Wrapped = lazy(() => import('./pages/Wrapped').then((module) => ({ default: module.Wrapped })));
const Feedback = lazy(() => import('./pages/Feedback').then((module) => ({ default: module.Feedback })));
const AdminDashboard = lazy(() =>
  import('./pages/AdminDashboard').then((module) => ({ default: module.AdminDashboard })),
);
// 公开发布的智能体聊天页（无需登录，嵌入 widget 指向这里）
const PublicAgentChat = lazy(() =>
  import('./pages/PublicAgentChat').then((module) => ({ default: module.PublicAgentChat })),
);
const CreativeCanvas = lazy(() =>
  import('./pages/CreativeCanvas').then((module) => ({ default: module.CreativeCanvas })),
);

const LoadingPage = () => (
  <div className="relative flex h-screen w-full flex-col items-center justify-center gap-4 overflow-hidden bg-[var(--background)]">
    <div className="aos-ambient-bg" aria-hidden="true" />
    <div className="aos-ambient-dots" aria-hidden="true" />
    <div className="aos-glass-surface relative z-10 flex flex-col items-center gap-3.5 rounded-3xl px-8 py-7">
      <svg className="h-11 w-11 animate-spin text-[var(--primary)]" viewBox="0 0 44 44" fill="none" aria-hidden="true">
        <circle cx="22" cy="22" r="18" stroke="currentColor" strokeOpacity="0.18" strokeWidth="3.5" />
        <path d="M22 4a18 18 0 0 1 18 18" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" />
      </svg>
      <p className="text-xs font-semibold tracking-wide text-[var(--muted-foreground)]">正在加载工作台...</p>
    </div>
  </div>
);

const NotFoundPage = () => (
  <div className="relative flex h-screen flex-col items-center justify-center overflow-hidden bg-[var(--background)] px-6 text-center">
    <div className="aos-ambient-bg" aria-hidden="true" />
    <div className="aos-ambient-dots" aria-hidden="true" />
    <div className="aos-glass-surface relative z-10 flex max-w-md flex-col items-center gap-4 rounded-3xl px-10 py-10">
      <p className="bg-gradient-to-br from-[var(--primary)] to-teal-500 bg-clip-text text-7xl font-bold tracking-tight text-transparent">
        404
      </p>
      <div className="space-y-1.5">
        <p className="text-lg font-semibold text-[var(--foreground)]">页面未找到</p>
        <p className="text-sm leading-relaxed text-[var(--muted-foreground)]">
          这个地址可能已经失效，或者链接输入有误。
        </p>
      </div>
      <Link
        to="/"
        className="mt-1 inline-flex items-center gap-1.5 rounded-2xl bg-[var(--primary)] px-5 py-2.5 text-sm font-semibold text-[var(--primary-foreground)] shadow-md transition-all hover:opacity-90 active:scale-[0.98] focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]"
      >
        返回首页
      </Link>
    </div>
  </div>
);

const PageFallback = () => (
  <div className="flex h-full min-h-[320px] w-full items-center justify-center bg-transparent p-6">
    <div className="flex flex-col items-center gap-2.5">
      <svg className="h-8 w-8 animate-spin text-[var(--primary)]" viewBox="0 0 44 44" fill="none" aria-hidden="true">
        <circle cx="22" cy="22" r="18" stroke="currentColor" strokeOpacity="0.18" strokeWidth="3.5" />
        <path d="M22 4a18 18 0 0 1 18 18" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" />
      </svg>
      <p className="text-xs text-[var(--muted-foreground)]">正在加载页面...</p>
    </div>
  </div>
);

const LazyPage: React.FC<{ title: string; errorKey?: string; children: React.ReactNode }> = ({
  title,
  errorKey,
  children,
}) => (
  <ErrorBoundary key={errorKey} title={title}>
    <Suspense fallback={<PageFallback />}>{children}</Suspense>
  </ErrorBoundary>
);

const AnimatedRoutes = () => {
  const location = useLocation();

  return (
    <Routes>
      {/* 统一持久化工作台外壳：左侧栏常驻不重载，Suspense 下沉到每条子路由，切页不闪白不丢外壳状态 */}
      <Route element={<AppShell />}>
        <Route path="/" element={<LazyPage errorKey={`home-${location.pathname}`} title="首页出错了"><Home /></LazyPage>} />
        <Route path="/chat" element={<ProtectedRoute><LazyPage errorKey={`chat-${location.pathname}`} title="对话页出错了"><Chat /></LazyPage></ProtectedRoute>} />
        <Route path="/agents" element={<ProtectedRoute><LazyPage errorKey={`agents-${location.pathname}`} title="智能体商店出错了"><AgentStore /></LazyPage></ProtectedRoute>} />
        <Route path="/agents/new" element={<ProtectedRoute><LazyPage errorKey={`agent-new-${location.pathname}`} title="智能体编辑器出错了"><AgentEditor /></LazyPage></ProtectedRoute>} />
        <Route path="/agents/:profileId/edit" element={<ProtectedRoute><LazyPage errorKey={`agent-edit-${location.pathname}`} title="智能体编辑器出错了"><AgentEditor /></LazyPage></ProtectedRoute>} />
        <Route path="/canvas" element={<ProtectedRoute><LazyPage errorKey={`canvas-${location.pathname}`} title="创作画布出错了"><CreativeCanvas /></LazyPage></ProtectedRoute>} />
        <Route path="/gallery" element={<ProtectedRoute><LazyPage errorKey={`gallery-${location.pathname}`} title="作品库出错了"><Gallery /></LazyPage></ProtectedRoute>} />
        <Route path="/knowledge" element={<ProtectedRoute><LazyPage errorKey={`knowledge-${location.pathname}`} title="知识库出错了"><Knowledge /></LazyPage></ProtectedRoute>} />
        <Route path="/feedback" element={<ProtectedRoute><LazyPage errorKey="feedback" title="反馈页出错了"><Feedback /></LazyPage></ProtectedRoute>} />
        <Route path="/admin" element={<ProtectedRoute requireAdmin><LazyPage errorKey={`admin-${location.pathname}`} title="管理后台出错了"><AdminDashboard /></LazyPage></ProtectedRoute>} />
      </Route>

      {/* 独立全屏页面（认证、年度报告、公开应用、404） */}
      <Route path="/login" element={<Suspense fallback={<LoadingPage />}><ErrorBoundary key={`login-${location.pathname}`} title="登录页出错了"><Login /></ErrorBoundary></Suspense>} />
      <Route path="/desktop/authorize" element={<Suspense fallback={<LoadingPage />}><ErrorBoundary key="desktop-authorize" title="桌面登录授权页出错了"><DesktopAuthorize /></ErrorBoundary></Suspense>} />
      <Route path="/signup" element={<Suspense fallback={<LoadingPage />}><ErrorBoundary key={`signup-${location.pathname}`} title="注册页出错了"><Signup /></ErrorBoundary></Suspense>} />
      <Route path="/wrapped" element={<ProtectedRoute><Suspense fallback={<LoadingPage />}><ErrorBoundary key="wrapped" title="年度报告出错了"><Wrapped /></ErrorBoundary></Suspense></ProtectedRoute>} />
      <Route path="/wrapped/:year" element={<ProtectedRoute><Suspense fallback={<LoadingPage />}><ErrorBoundary key={`wrapped-${location.pathname}`} title="年度报告出错了"><Wrapped /></ErrorBoundary></Suspense></ProtectedRoute>} />
      <Route path="/app/:slug" element={<Suspense fallback={<LoadingPage />}><ErrorBoundary key={`public-agent-${location.pathname}`} title="应用页出错了"><PublicAgentChat /></ErrorBoundary></Suspense>} />
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
};

function AppContent() {
  const location = useLocation();
  // 演示模式：?demo=1 在路由跳转间保持（Router 用 history API，不会重载 main.tsx）
  useEffect(() => {
    const demo = new URLSearchParams(location.search).get('demo');
    if (demo === '1' || demo === 'true') {
      document.documentElement.setAttribute('data-demo', '1');
    }
  }, [location.search]);
  return (
    <>
      <DemoReelHost />
      <ActivityHub />
      <GlobalAnnouncementLayer />
      <ErrorBoundary>
        <AnimatedRoutes />
      </ErrorBoundary>
      <FeedbackLauncher />
      <Toaster />
    </>
  );
}

function App() {
  // ForesightJS：初始化意图预测（仅预取 chunk，无副作用）
  useEffect(() => {
    void import('./lib/foresight').then((m) => m.initForesight());
  }, []);

  // 权限自动刷新：管理员改了角色 / 权限矩阵后，无需重新登录 ——
  // 挂载时拉一次 /auth/me，窗口聚焦时再拉，并每 60s 兜底轮询；
  // fetchCurrentUser 会写回 localStorage 并通知 usePermission 重渲染。
  useEffect(() => {
    const refresh = () => {
      if (!isAuthenticated()) return;
      void fetchCurrentUser().catch(() => {});
    };
    refresh();
    window.addEventListener('focus', refresh);
    const timer = window.setInterval(refresh, 60_000);
    return () => {
      window.removeEventListener('focus', refresh);
      window.clearInterval(timer);
    };
  }, []);
  return (
    <QueryClientProvider client={queryClient}>
      <Router>
        {/* 全局 reduced-motion：系统开启"减少动态效果"时，所有 motion 组件
            自动降级为瞬时切换。此前只覆盖了 CSS 动画与 12 个手动调
            useReducedMotion 的组件，AppShell 侧栏 300% 宽度的位移动效
            在 reduced-motion 下照跑（前庭敏感用户的主要触发源）。 */}
        <MotionConfig reducedMotion="user">
          <AppContent />
        </MotionConfig>
      </Router>
    </QueryClientProvider>
  );
}

export default App;
