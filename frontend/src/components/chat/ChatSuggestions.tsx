import React from 'react';
import { motion, useReducedMotion } from 'motion/react';
import {
  ArrowUpRight,
  Mail,
  Presentation,
  Sparkles,
  Table2,
} from 'lucide-react';
import { RandomMascot } from '../ui/RandomMascot';
import { cn } from '../../lib/utils';
import { useChatStore, type ChatMode } from '../../stores/chatStore';

/**
 * 空会话的灵感入口：按用户**实际可用的内置智能体**生成卡片。
 *
 * 设计取舍（对齐用户要求）：
 * - 卡片来自 ``getMyAgents()``（后端已按上架状态 / 受众 / 权限过滤），
 *   用户看不到自己没有权限的智能体，前端不再硬编码能力清单；
 * - 点智能体卡 = 切到该智能体 + 填入一条能体现它能力的示例任务，
 *   而不是只把文本塞进输入框（那样用户仍停在原智能体上）；
 * - 通用助手占用原来「网站工程师」的位置：个人主页 / 写作 / 代码类需求
 *   由它承接，示例任务刻意强调「设计克制、没有 AI 味」。
 */

const BUILTIN_CARDS: Record<
  string,
  { icon: React.ReactNode; tone: string; tag: string; prompt: string }
> = {
  ppt: {
    icon: <Presentation size={17} />,
    tone: 'aos-tone-amber',
    tag: 'SVG · 原生 PPTX',
    prompt: '做一份 10 页的季度经营复盘 PPT，商务简洁风，直接生成',
  },
  general: {
    icon: <Sparkles size={17} />,
    tone: 'aos-tone-sky',
    tag: '日常 · 写作 · 代码',
    prompt: '写一个 HTML 版好看的个人主页，设计克制、没有 AI 味',
  },
  office: {
    icon: <Table2 size={17} />,
    tone: 'aos-tone-emerald',
    tag: '文档 · 表格',
    prompt: '生成一份带同比公式的季度营收汇总 Excel，按大区拆分',
  },
  email: {
    icon: <Mail size={17} />,
    tone: 'aos-tone-teal',
    tag: 'IMAP · SMTP',
    prompt: '汇总本周未读的重要邮件，并按优先级起草回复建议',
  },
};

/** 内置智能体的展示顺序（通用助手替代网站工程师位） */
const BUILTIN_ORDER = ['ppt', 'general', 'office', 'email'];

interface ChatSuggestionsProps {
  onSelect: (text: string) => void;
}

export const ChatSuggestions: React.FC<ChatSuggestionsProps> = ({ onSelect: _onSelect }) => {
  const reducedMotion = useReducedMotion();
  const agentProfiles = useChatStore((s) => s.agentProfiles);
  const setSelectedAgentProfileId = useChatStore((s) => s.setSelectedAgentProfileId);
  const setChatMode = useChatStore((s) => s.setChatMode);
  const setInputValue = useChatStore((s) => s.setInputValue);

  // 只展示用户实际可用的内置智能体（getMyAgents 已按权限/受众过滤）
  const agentCards = React.useMemo(
    () =>
      BUILTIN_ORDER.map((slug) => {
        const agent = agentProfiles.find((a) => a.slug === slug);
        const meta = BUILTIN_CARDS[slug];
        return agent && meta ? { agent, ...meta } : null;
      }).filter((card): card is NonNullable<typeof card> => card !== null),
    [agentProfiles],
  );

  const pickAgent = (agentId: number, mode: string, text: string) => {
    setSelectedAgentProfileId(agentId);
    setChatMode(mode as ChatMode);
    setInputValue(text);
  };

  return (
    /* 外层负责滚动、内层用 m-auto 居中：
       内容超高时 justify-center 会把顶部裁掉（标题被切、滚不回去），
       margin:auto 在有余量时居中、不足时从顶部开始并完整可滚。 */
    <div className="h-full overflow-y-auto">
      <div className="m-auto flex w-full max-w-2xl flex-col items-center px-4 py-4">
        {/* 矮视口（≈720px 窗口）藏掉吉祥物：内容要能整屏放下，不靠滚动 */}
        <div className="relative mb-3 hidden items-center justify-center [@media(min-height:840px)]:flex">
          {/* Subtle orbital SVG halo */}
          <svg
            className="pointer-events-none absolute -inset-5 h-[112px] w-[112px] text-[var(--primary)]/25"
            viewBox="0 0 168 168"
            fill="none"
            aria-hidden="true"
          >
            <circle cx="84" cy="84" r="74" stroke="currentColor" strokeWidth="1" strokeDasharray="4 6" />
            <circle cx="84" cy="10" r="3.5" fill="currentColor" />
            <circle cx="152" cy="112" r="2.5" fill="currentColor" opacity="0.65" />
          </svg>
          <div className="relative z-10 flex h-[76px] w-[76px] items-center justify-center rounded-full bg-[var(--surface-1)]/60 shadow-lg backdrop-blur-xl ring-1 ring-[var(--border-subtle)]">
            <RandomMascot size={62} className="opacity-95" />
          </div>
          <motion.div
            animate={reducedMotion ? undefined : { y: [0, -4, 0] }}
            transition={reducedMotion ? undefined : { duration: 3, repeat: Infinity, ease: 'easeInOut' }}
            className="aos-glass-surface absolute -right-12 -top-3 z-20 flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold text-[var(--foreground)]"
          >
            <span>Hello!</span>
            <svg
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="fill-amber-400 text-amber-400"
              aria-hidden="true"
            >
              <path d="M18 10h-1.26A8 8 0 1 0 9 20h9a5 5 0 0 0 0-10z" />
            </svg>
          </motion.div>
        </div>

        <h1 className="mb-1.5 text-lg font-bold tracking-tight text-[var(--foreground)]">
          今天想让智能体帮你做什么？
        </h1>
        <p className="mb-4 max-w-md text-center text-[13px] leading-relaxed text-[var(--muted-foreground)]">
          选一个内置智能体开始，或直接在输入框描述任务。
        </p>

        {/* ── 内置智能体：点卡片即切换智能体并填入示例任务 ── */}
        {agentCards.length > 0 && (
          <section className="w-full">
            <div className="mb-2.5 flex items-baseline justify-between px-1">
              <h2 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">
                内置智能体
              </h2>
              <span className="text-[10.5px] text-[var(--muted-foreground)]">
                按你的权限展示
              </span>
            </div>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {agentCards.map((card, i) => (
                <motion.button
                  key={card.agent.slug}
                  type="button"
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: 0.05 + i * 0.05, duration: 0.32, ease: [0.16, 1, 0.3, 1] }}
                  onClick={() => pickAgent(card.agent.id, card.agent.response_mode, card.prompt)}
                  title={card.agent.description}
                  className={cn(
                    'aos-glass-surface aos-sheen-hover group flex flex-col gap-1.5 rounded-2xl p-3 text-left',
                    'active:scale-[0.985] focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]',
                  )}
                >
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2.5">
                      <div
                        className={cn(
                          'flex h-8 w-8 shrink-0 items-center justify-center rounded-xl transition-transform duration-200 group-hover:scale-105',
                          card.tone,
                        )}
                      >
                        {card.icon}
                      </div>
                      <span className="truncate text-sm font-semibold text-[var(--foreground)]">
                        {card.agent.name}
                      </span>
                      <span className="shrink-0 rounded-full bg-[var(--surface-2)] px-2 py-0.5 text-[10px] font-medium text-[var(--muted-foreground)]">
                        {card.tag}
                      </span>
                    </div>
                    <ArrowUpRight
                      size={15}
                      className="shrink-0 text-[var(--muted-foreground)] opacity-0 transition-all duration-200 group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:opacity-100"
                    />
                  </div>
                  <p className="line-clamp-1 text-[11.5px] leading-5 text-[var(--muted-foreground)]">
                    {card.prompt}
                  </p>
                </motion.button>
              ))}
            </div>
          </section>
        )}
      </div>
    </div>
  );
};
