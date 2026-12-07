import React, { useState, useEffect, useCallback, useRef, useMemo } from 'react';
import { motion } from 'motion/react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowRight,
  ArrowUp,
  ArrowUpRight,
  Bot,
  Cpu,
  Globe,
  Mail,
  Paperclip,
  Plus,
  Presentation,
  Play,
  RefreshCcw,
  Search,
  Table2,
  X,
} from 'lucide-react';
import { useQuery } from '@tanstack/react-query';
import { AgentSelector } from '../components/ui/AgentSelector';
import { ApprovalPolicySelector } from '../components/ui/ApprovalPolicySelector';
import { ArtifactMiniPreview, type MiniPreviewKind } from '../components/ui/ArtifactMiniPreview';
import { InlineSpinner } from '../components/ui/Skeletons';
import { getStoredUser } from '../services/authService';
import { isAdmin } from '../services/authTokenStore';
import { listGallery } from '../services/websiteService';
import { useLazyCount } from '../lib/useLazyCount';
import { AgentProfile, getMyAgents } from '../services/agentProfileService';
import { cn } from '../lib/utils';

const QUICK_STARTS = [
  { text: '根据 Q4 华东区销售数据，设计一份 10 页商务风季度复盘 PPT', label: 'Q4 季度复盘 PPT', tag: 'SVG', mode: 'ppt', icon: Presentation, color: '#EA580C' },
  { text: '为 AI 硬件新品设计一个极简官网落地页，包含预约表单', label: '产品发布落地页', tag: 'React', mode: 'website', icon: Globe, color: '#0284C7' },
  { text: '清洗上传的营收明细表，按大区汇总同比增速并生成 Excel', label: '营收数据报表', tag: 'Excel', mode: 'general', icon: Table2, color: '#059669' },
  { text: '检索本周核心客户的未读邮件并起草回复建议', label: '重要邮件汇总', tag: 'IMAP', mode: 'general', icon: Mail, color: '#0D9488' },
] as const;

const WORKFLOW_CARDS = [
  {
    id: 'ppt',
    category: 'ppt',
    badge: '内置',
    cap: 'SVG → PPTX',
    title: 'PPT 设计师',
    desc: '原生矢量排版，支持风格切换与一键导出可编辑母版',
    mode: 'ppt',
    image: '/images/workflows/ppt.jpg',
    prompt: '帮我制作一份 10 页极简商务风季度复盘 PPT，包含核心 KPI 与行动计划',
  },
  {
    id: 'website',
    category: 'website',
    badge: '内置',
    cap: 'React / Vue',
    title: '网站工程师',
    desc: '从需求到响应式页面原型，支持短链预览与代码导出',
    mode: 'website',
    image: '/images/workflows/website.jpg',
    prompt: '设计一个极简风格的 AI 产品官网落地页，包含交互式特性与预约表单',
  },
  {
    id: 'office',
    category: 'office',
    badge: '内置',
    cap: '原生可编辑',
    title: '办公文档与表格助手',
    desc: '浏览器内直接预览编辑电子表格与 Word，保留动态公式',
    mode: 'general',
    image: '/images/workflows/office.jpg',
    prompt: '清洗上传的营收明细表，按大区汇总同比增速并生成带公式的 Excel 报表',
  },
  {
    id: 'knowledge',
    category: 'knowledge',
    badge: 'RAG',
    cap: '图谱 · 邮箱',
    title: '知识图谱与邮箱助手',
    desc: '企业知识库精准溯源、邮件自动归纳与安全起草发送',
    mode: 'general',
    image: '/images/workflows/knowledge.jpg',
    prompt: '检索知识库中的交付规范，并汇总本周核心客户的未读重要邮件',
  },
] as const;

interface ShowcaseArtifact {
  id: string;
  type: MiniPreviewKind;
  filterKey: 'ppt' | 'website' | 'office' | 'report';
  title: string;
  meta: string;
  slug: string;
  /** 演示卡：点击带入对话 */
  mode?: string;
  prompt?: string;
  /** 真实已发布作品：点击直接打开短链/部署地址 */
  href?: string;
  /** 真实封面（PPT 首屏 SVG / 网站截图），有则覆盖在占位图上 */
  coverUrl?: string;
  /** 访问量（真实作品展示用；演示卡没有） */
  views?: number;
}

const SHOWCASE_ARTIFACTS: ShowcaseArtifact[] = [
  { id: 'g1', type: 'ppt', filterKey: 'ppt', title: '2026 Q4 季度经营复盘', meta: '12 页 · SVG 矢量', slug: '/app/q4-review', mode: 'ppt', prompt: '参考季度经营复盘结构，帮我生成一份 12 页 SVG 矢量 PPT' },
  { id: 'g2', type: 'website', filterKey: 'website', title: 'AgenticOS 3.2 产品发布页', meta: 'React · 短链预览', slug: '/app/launch-v3', mode: 'website', prompt: '生成一个极简风格的产品发布落地页，支持响应式预览' },
  { id: 'g3', type: 'office', filterKey: 'office', title: '华东区营收与预算达成表', meta: '电子表格 · 14 公式', slug: '/app/q4-sheet', mode: 'general', prompt: '生成一份带同比、环比与预算达成率公式的营收汇总 Excel 表' },
  { id: 'g4', type: 'report', filterKey: 'report', title: '供应链风险知识图谱分析', meta: 'LlamaIndex · 38 节点', slug: '/app/risk-kg', mode: 'general', prompt: '基于企业知识库生成供应链风险分析报告与关键关系图谱' },
];

/** 卡片预览：通用矢量占位 + 真实封面（PPT 首屏 SVG / 网站截图）淡入覆盖 */
const CardPreview: React.FC<{ kind: MiniPreviewKind; coverUrl?: string; aspect: string }> = ({
  kind,
  coverUrl,
  aspect,
}) => {
  const [loaded, setLoaded] = React.useState(false);
  return (
    <div className={cn('relative w-full overflow-hidden rounded-xl border border-[var(--border-subtle)]', aspect)}>
      <ArtifactMiniPreview kind={kind} />
      {coverUrl && (
        <img
          src={coverUrl}
          alt=""
          loading="lazy"
          onLoad={() => setLoaded(true)}
          className={cn(
            'absolute inset-0 h-full w-full object-cover object-top transition-opacity duration-300',
            loaded ? 'opacity-100' : 'opacity-0',
          )}
        />
      )}
    </div>
  );
};

export const Home = () => {
  const [inputValue, setInputValue] = useState('');
  // 首页执行策略：与对话页共用三档口径，随首条消息带到 /chat。
  // 默认 auto（只读自动放行），管理员可切到 full。
  const [approvalMode, setApprovalMode] = useState<'ask' | 'auto' | 'full'>('auto');
  const [agentProfiles, setAgentProfiles] = useState<AgentProfile[]>([]);
  const [agentsState, setAgentsState] = useState<'idle' | 'loading' | 'error'>('idle');
  const [selectedAgentProfileId, setSelectedAgentProfileId] = useState<number | null>(null);
  const [wfFilter, setWfFilter] = useState<string>('all');
  const [galFilter, setGalFilter] = useState<string>('all');
  const [galSearch, setGalSearch] = useState<string>('');
  const [showBottomBar, setShowBottomBar] = useState(false);
  /** 宣传片浮层：点封面才挂载 <video>（4MB，不占首屏） */
  const [showPromo, setShowPromo] = useState(false);

  const navigate = useNavigate();
  const scrollRef = useRef<HTMLDivElement>(null);
  const heroComposerRef = useRef<HTMLDivElement>(null);
  const heroTextareaRef = useRef<HTMLTextAreaElement>(null);

  const [user] = useState(() => getStoredUser());
  const isLoggedIn = Boolean(user);
  const platformAdmin = isAdmin();

  // 真实作品：首页「作品库」区优先展示已发布作品（点开即看短链）；
  // 没有作品（或未登录/接口失败）时回退到内置演示卡。
  // 与 /gallery 共用 queryKey，审批/发布后两处缓存一起失效。
  const galleryQuery = useQuery({
    queryKey: ['gallery'],
    queryFn: listGallery,
    enabled: isLoggedIn,
    staleTime: 30_000,
  });
  const selectedAgent = agentProfiles.find((a) => a.id === selectedAgentProfileId) || null;
  const hasAppliedDefaultRef = useRef(false);

  const loadAgents = useCallback(() => {
    if (!isLoggedIn) return;
    setAgentsState('loading');
    getMyAgents()
      .then((res) => {
        setAgentProfiles(res.items);
        if (!hasAppliedDefaultRef.current) {
          const general = res.items.find((a) => a.slug === 'general');
          if (general) setSelectedAgentProfileId(general.id);
          hasAppliedDefaultRef.current = true;
        }
        setAgentsState('idle');
      })
      .catch(() => setAgentsState('error'));
  }, [isLoggedIn]);

  useEffect(() => {
    loadAgents();
  }, [loadAgents]);

  useEffect(() => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    const onScroll = () => {
      const hero = heroComposerRef.current;
      if (!hero) return;
      const scrollerRect = scroller.getBoundingClientRect();
      const heroRect = hero.getBoundingClientRect();
      setShowBottomBar(heroRect.bottom < scrollerRect.top + 36);
    };
    scroller.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
    return () => scroller.removeEventListener('scroll', onScroll);
  }, []);

  const navigateToChat = (message: string, modeOverride?: string) => {
    const trimmed = message.trim();
    if (!trimmed) return;
    if (!isLoggedIn) {
      navigate('/login', { state: { from: trimmed } });
      return;
    }
    const targetMode = modeOverride || selectedAgent?.response_mode || 'general';
    const targetProfileId = modeOverride
      ? agentProfiles.find((a) => a.response_mode === modeOverride)?.id ?? null
      : selectedAgentProfileId;
    navigate('/chat', {
      state: {
        initialMessage: trimmed,
        mode: targetMode,
        agentProfileId: targetProfileId,
        approvalMode: platformAdmin ? approvalMode : approvalMode === 'full' ? 'auto' : approvalMode,
      },
    });
  };

  const handleSend = () => navigateToChat(inputValue);

  const handleKeyDown = (e: React.KeyboardEvent) => {
    const nativeEvent = e.nativeEvent as KeyboardEvent;
    if (nativeEvent.isComposing || e.key === 'Process') return;
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  // 精选卡片必须跟着权限走：agentProfiles 是后端按 audience/visibility 过滤后的
  // 可用智能体（如网站工程师仅管理员可用），硬编码卡片会让无权用户看到点不动的入口。
  const availableModes = new Set(agentProfiles.map((a) => a.response_mode));
  const visibleWorkflows = WORKFLOW_CARDS.filter((w) => availableModes.has(w.mode));
  const filteredWorkflows =
    wfFilter === 'all' ? visibleWorkflows : visibleWorkflows.filter((w) => w.category === wfFilter);

  const realArtifacts = useMemo<ShowcaseArtifact[]>(() => {
    return (galleryQuery.data ?? []).map((item) => {
      const itemType = item.item_type ?? 'website';
      const filterKey: ShowcaseArtifact['filterKey'] =
        itemType === 'ppt' ? 'ppt'
          : itemType === 'website' ? 'website'
            : itemType === 'sheet' ? 'office'
              : 'report';
      const type: MiniPreviewKind =
        itemType === 'ppt' ? 'ppt'
          : itemType === 'website' ? 'website'
            : itemType === 'sheet' ? 'office'
              : 'report';
      // 私密站点必须用带令牌的 access_url —— 直接用 deploy_url（/sites/...）
      // 会被后端 403「缺少访问令牌」（用户从首页点卡片实测踩到）。
      const openUrl =
        item.visibility === 'private' && item.access_url
          ? item.access_url
          : item.short_url ?? item.deploy_url ?? undefined;
      return {
        id: `gallery-${item.id}`,
        type,
        filterKey,
        title: item.title?.trim() || item.project_slug,
        meta: item.kind_label || item.stack || (itemType === 'website' ? '网站' : '已发布作品'),
        slug: item.short_url || (item.visibility === 'private' ? '私密访问' : '已发布'),
        href: openUrl,
        coverUrl: item.cover_url ?? undefined,
        views: item.view_count ?? 0,
      };
    });
  }, [galleryQuery.data]);

  const filteredArtifacts = useMemo(() => {
    const q = galSearch.trim().toLowerCase();
    // 有真实作品就展示真实作品；没有才回退演示卡（避免新部署环境一片空白）
    const source = realArtifacts.length > 0 ? realArtifacts : SHOWCASE_ARTIFACTS;
    return source.filter(
      (item) =>
        (galFilter === 'all' || item.filterKey === galFilter) &&
        (!q || item.title.toLowerCase().includes(q) || item.meta.toLowerCase().includes(q)),
    );
  }, [galFilter, galSearch, realArtifacts]);

  // 瀑布流懒加载：一次只渲染 12 张，滚到底自动追加（筛选/搜索变化时重置）
  const { visibleCount, sentinelRef } = useLazyCount(
    filteredArtifacts.length,
    12,
    `${galFilter}|${galSearch}`,
  );
  const shownArtifacts = filteredArtifacts.slice(0, visibleCount);

  return (
    <motion.div
      key="home"
      initial={false}
      exit={{ opacity: 0, transition: { duration: 0.2 } }}
      className="relative flex h-full w-full overflow-hidden font-sans text-[var(--foreground)]"
    >
      <div className="relative z-10 flex h-full min-w-0 flex-1 flex-col overflow-hidden">
        <div ref={scrollRef} id="main-content" className="min-h-0 flex-1 overflow-y-auto px-1 pb-28 sm:px-3">
          <div className="mx-auto w-full max-w-[1140px] px-1 sm:px-4">
            {/* Hero 区 + 原型同款动态 SVG 星环 */}
            <section className="relative flex flex-col items-center pb-7 pt-5 text-center sm:pt-9">
              <svg
                className="pointer-events-none absolute -top-2 left-1/2 h-[120px] w-[480px] max-w-full -translate-x-1/2 opacity-90 motion-reduce:[&_animate]:hidden"
                viewBox="0 0 480 120"
                fill="none"
                aria-hidden="true"
              >
                <ellipse cx="240" cy="64" rx="210" ry="38" stroke="#EA580C" strokeOpacity="0.32" strokeWidth="1.2" className="aos-svg-flow" />
                <ellipse cx="240" cy="64" rx="150" ry="26" stroke="#0284C7" strokeOpacity="0.28" strokeWidth="1.2" strokeDasharray="3 6" />
                <circle cx="56" cy="52" r="3.4" fill="#EA580C" fillOpacity="0.75" />
                <circle cx="424" cy="56" r="3.8" fill="#0284C7" fillOpacity="0.7" />
                <circle cx="385" cy="24" r="2.6" fill="#0D9488" fillOpacity="0.7" />
              </svg>

              <motion.h1
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.36, ease: [0.22, 1, 0.36, 1] }}
                className="relative z-10 text-[28px] font-bold leading-tight tracking-tight text-[var(--foreground)] sm:text-[38px]"
              >
                今天想让智能体帮你做什么？
              </motion.h1>
              <motion.p
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.05, duration: 0.36, ease: [0.22, 1, 0.36, 1] }}
                className="relative z-10 mt-2.5 max-w-xl text-[13.5px] text-[var(--muted-foreground)] sm:text-[14.5px]"
              >
                多智能体协同创作 · 支持 PPT、网站、办公文档与邮件 · 工具级人工审批
              </motion.p>

              {/* 主输入框卡片（1:1 复刻原型白底圆角卡片 + 底部胶囊控制栏） */}
              <motion.div
                ref={heroComposerRef}
                initial={{ opacity: 0, y: 12 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.08, duration: 0.4, ease: [0.22, 1, 0.36, 1] }}
                className="aos-composer-card relative z-10 mt-6 w-full max-w-[820px] rounded-[24px] p-4 text-left sm:p-5"
              >
                <textarea
                  ref={heroTextareaRef}
                  aria-label="输入消息"
                  rows={3}
                  value={inputValue}
                  onChange={(e) => setInputValue(e.target.value)}
                  onKeyDown={handleKeyDown}
                  maxLength={4000}
                  placeholder="描述你的任务目标，按 Enter 直接执行（往下滑动页面试试底部悬浮输入框）..."
                  className="w-full resize-none border-0 bg-transparent text-[15px] leading-relaxed text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
                />
                <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {/* 上传文件：原型 Composer 的首个胶囊按钮。文件选择能力在对话页，
                        这里跳到对话页让用户用真实上传入口，不伪造消息。 */}
                    <button
                      type="button"
                      onClick={() => navigate('/chat')}
                      className="aos-pill-btn"
                      title="上传文件（在对话页上传）"
                    >
                      <Paperclip size={14} style={{ color: '#0284C7' }} />
                      <span>上传文件</span>
                    </button>

                    {user ? (
                      agentsState === 'error' ? (
                        <span className="flex items-center gap-2 text-xs text-[var(--muted-foreground)]">
                          智能体加载失败
                          <button type="button" onClick={loadAgents} className="font-semibold text-[var(--foreground)] underline">
                            重试
                          </button>
                        </span>
                      ) : agentProfiles.length > 0 ? (
                        <AgentSelector
                          agents={agentProfiles}
                          selectedId={selectedAgentProfileId}
                          onSelect={(agent) => setSelectedAgentProfileId(agent.id)}
                          variant="full"
                          placement="bottom"
                        />
                      ) : (
                        <InlineSpinner label="加载智能体…" />
                      )
                    ) : (
                      <button type="button" onClick={() => navigate('/login')} className="aos-pill-btn">
                        <Bot size={14} style={{ color: '#EA580C' }} />
                        <span>PPT 设计师</span>
                      </button>
                    )}

                    <div className="hidden sm:block">
                      <ApprovalPolicySelector
                        value={approvalMode}
                        onChange={setApprovalMode}
                        isAdmin={platformAdmin}
                        placement="bottom"
                      />
                    </div>

                    <span className="aos-glass-surface hidden items-center gap-1.5 rounded-full px-3 py-1.5 text-xs text-[var(--muted-foreground)] sm:inline-flex">
                      <Cpu size={14} style={{ color: '#0D9488' }} />
                      <span>默认模型</span>
                    </span>
                  </div>

                  <button
                    type="button"
                    onClick={handleSend}
                    disabled={!inputValue.trim()}
                    aria-label="发送消息"
                    className="aos-cta-pill ml-auto disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <span>开始执行</span>
                    <ArrowUp size={14} />
                  </button>
                </div>
              </motion.div>

              {/* 试一试快捷芯片 —— 不设 z-index：composer 卡片（z-10）里的
                  智能体下拉要能盖过这一行，两者同 z-index 时会按 DOM 顺序
                  让后面的芯片压住菜单（实测下拉顶部被遮）。 */}
              <div className="relative mt-4 flex max-w-[820px] flex-wrap items-center justify-center gap-2">
                <span className="mr-1 text-xs text-[var(--muted-foreground)]">试一试</span>
                {QUICK_STARTS.map((item) => (
                  <button
                    key={item.label}
                    type="button"
                    onClick={() => navigateToChat(item.text, item.mode)}
                    className="aos-pill-btn aos-glass-surface !py-1.5 !text-xs"
                  >
                    <item.icon size={14} style={{ color: item.color }} />
                    <span>{item.label}</span>
                    <span className="text-[10.5px] text-[var(--muted-foreground)]">{item.tag}</span>
                  </button>
                ))}
                {/* 宣传片：并进「试一试」这一行末尾，不单独占一行；点击才挂载视频 */}
                <button
                  type="button"
                  onClick={() => setShowPromo(true)}
                  className="aos-pill-btn !py-1.5 !text-xs text-[var(--muted-foreground)] opacity-70 transition-opacity hover:opacity-100"
                  aria-label="播放 AgenticOS 产品宣传片"
                  title="产品宣传片（60 秒）"
                >
                  <Play size={11} fill="currentColor" />
                  <span>宣传片</span>
                </button>
              </div>
            </section>

            {showPromo && (
              <div
                className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
                role="dialog"
                aria-modal="true"
                onClick={() => setShowPromo(false)}
              >
                <div className="relative w-full max-w-5xl" onClick={(e) => e.stopPropagation()}>
                  <video
                    src="/media/agenticos-promo.mp4"
                    poster="/media/agenticos-promo-poster.jpg"
                    controls
                    autoPlay
                    playsInline
                    className="w-full rounded-xl bg-black shadow-2xl"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPromo(false)}
                    aria-label="关闭"
                    className="absolute -right-2 -top-10 rounded-full bg-white/15 p-2 text-white transition-colors hover:bg-white/25"
                  >
                    <X size={18} />
                  </button>
                </div>
              </div>
            )}

            {/* Section 1: 精选智能体与场景套件（1:1 复刻原版摄影视觉卡） */}
            <section className="mt-3">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="mr-2 text-[16px] font-semibold text-[var(--foreground)]">精选智能体与场景套件</h2>
                  {[
                    { id: 'all', label: '全部' },
                    { id: 'ppt', label: '演示文稿' },
                    { id: 'website', label: '前端构建' },
                    { id: 'office', label: '办公表格' },
                    { id: 'knowledge', label: '知识与邮件' },
                  ].map((tab) => (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => setWfFilter(tab.id)}
                      className={cn('aos-pill-btn !py-1 !px-3 !text-xs', wfFilter === tab.id && 'active')}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  onClick={() => navigate('/agents')}
                  className="inline-flex items-center gap-1 border-0 bg-transparent text-xs font-medium text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer"
                >
                  <span>全部 {agentProfiles.length} 个可用智能体</span>
                  <ArrowRight size={14} />
                </button>
              </div>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                {filteredWorkflows.map((w) => (
                  <button
                    key={w.id}
                    type="button"
                    onClick={() => navigateToChat(w.prompt, w.mode)}
                    className="aos-workflow-card group text-left"
                  >
                    <img src={w.image} alt={w.title} loading="lazy" />
                    <div className="aos-workflow-scrim" />
                    <div className="absolute left-3 right-3 top-3 flex items-center justify-between gap-2">
                      <span className="aos-glass-tag rounded-full px-2.5 py-0.5 text-[10.5px] font-medium">
                        {w.badge}
                      </span>
                      <span className="aos-glass-tag rounded-full px-2.5 py-0.5 text-[10.5px] font-medium">
                        {w.cap}
                      </span>
                    </div>
                    <div className="absolute bottom-3.5 left-3.5 right-3.5 flex items-end justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-[15px] font-semibold leading-snug text-white">{w.title}</div>
                        <div className="mt-0.5 line-clamp-1 text-[11.5px] text-white/75">{w.desc}</div>
                      </div>
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--surface-1)] text-[#141416] shadow-md transition-transform duration-200 group-hover:scale-110">
                        <ArrowUpRight size={16} />
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            </section>

            {/* Section 2: 产物预览与快捷搜索区（1:1 补齐截图 1 中下区域） */}
            <section className="mt-10">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  {[
                    { id: 'all', label: '全部产物' },
                    { id: 'ppt', label: 'PPT 演示' },
                    { id: 'website', label: '交互网站' },
                    { id: 'office', label: '办公表格' },
                    { id: 'report', label: '知识报告' },
                  ].map((tab) => (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => setGalFilter(tab.id)}
                      className={cn('aos-pill-btn !py-1.5 !px-3.5 !text-xs', galFilter === tab.id && 'active')}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>

                <div className="flex items-center gap-2">
                  <div className="relative">
                    <Search
                      size={14}
                      className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
                    />
                    <input
                      type="text"
                      value={galSearch}
                      onChange={(e) => setGalSearch(e.target.value)}
                      placeholder="搜索产物、模板..."
                      className="aos-glass-surface w-44 rounded-full py-1.5 pl-8 pr-3 text-xs text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)] focus:border-[var(--border-strong)] sm:w-52"
                    />
                  </div>
                  <button
                    type="button"
                    onClick={() => navigate('/gallery')}
                    className="hidden items-center gap-1 border-0 bg-transparent text-xs font-medium text-[var(--muted-foreground)] hover:text-[var(--foreground)] sm:inline-flex cursor-pointer"
                  >
                    <span>作品库</span>
                    <ArrowRight size={14} />
                  </button>
                </div>
              </div>

              {filteredArtifacts.length === 0 ? (
                <div className="aos-glass-surface rounded-2xl py-10 text-center text-xs text-[var(--muted-foreground)]">
                  没有匹配的产物
                </div>
              ) : (
                /* 瀑布流：CSS columns + break-inside-avoid，卡片预览按类型错落高度 */
                <div className="columns-1 gap-4 sm:columns-2 lg:columns-3 xl:columns-4">
                  {shownArtifacts.map((item, idx) => {
                    // 四种高度循环，形成错落瀑布流（ppt 偏高、website 中、office 矮、report 中高）
                    const previewAspect = ['aspect-[4/3]', 'aspect-[16/11]', 'aspect-[16/9]', 'aspect-[3/2]'][idx % 4];
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => {
                          // 真实作品：直接打开短链/部署地址；演示卡：带入对话
                          if (item.href) {
                            window.open(item.href, '_blank', 'noopener,noreferrer');
                          } else {
                            navigateToChat(item.prompt ?? '', item.mode);
                          }
                        }}
                        className="aos-glass-surface aos-surface-interactive group mb-4 flex w-full break-inside-avoid flex-col gap-3 rounded-2xl p-3 text-left cursor-pointer"
                      >
                        <CardPreview kind={item.type} coverUrl={item.coverUrl} aspect={previewAspect} />
                        <div className="px-1">
                          <div className="truncate text-[13.5px] font-semibold text-[var(--foreground)]">{item.title}</div>
                          <div className="mt-1 flex items-center justify-between text-[11px] text-[var(--muted-foreground)]">
                            <span>{item.meta}</span>
                            {item.views != null ? (
                              <span>{item.views} 次浏览</span>
                            ) : (
                              <span className="font-mono">{item.slug}</span>
                            )}
                          </div>
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
              {visibleCount < filteredArtifacts.length && (
                <div
                  ref={sentinelRef}
                  className="flex items-center justify-center py-5 text-xs text-[var(--muted-foreground)]"
                >
                  <RefreshCcw size={13} className="mr-2 animate-spin" />
                  正在加载更多（{visibleCount} / {filteredArtifacts.length}）
                </div>
              )}
            </section>
          </div>
        </div>
      </div>

      {/* 下滑后底部居中自动浮现的毛玻璃快捷输入框 */}
      <div
        className={cn(
          'aos-floating-bottom-bar flex items-center gap-2 rounded-full px-3 py-2',
          showBottomBar && 'aos-visible',
        )}
      >
        <button
          type="button"
          onClick={() => {
            scrollRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
            setTimeout(() => heroTextareaRef.current?.focus(), 250);
          }}
          aria-label="回到顶部输入"
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--secondary)] text-[var(--muted-foreground)] hover:text-[var(--foreground)] cursor-pointer"
        >
          <Plus size={16} />
        </button>
        <input
          type="text"
          value={inputValue}
          onChange={(e) => setInputValue(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="描述你想执行的任务..."
          className="min-w-0 flex-1 border-0 bg-transparent px-1 text-[13.5px] text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
        />
        <button
          type="button"
          onClick={handleSend}
          disabled={!inputValue.trim()}
          aria-label="发送"
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--primary)] text-[var(--primary-foreground)] cursor-pointer disabled:opacity-40"
        >
          <ArrowUp size={15} />
        </button>
      </div>
    </motion.div>
  );
};
