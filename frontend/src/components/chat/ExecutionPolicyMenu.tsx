/**
 * 执行策略入口（审批档位）。
 *
 * 视觉与首页 Composer 的 ApprovalPolicySelector 同款：自绘 motion 下拉
 * （rounded-xl / 不透明 surface-1 / 彩色图标 chip / 选中态 ring），不是
 * shadcn Popover —— 两个页面的同一设置项必须长得像同一个东西。
 */
import React from 'react';
import { motion, AnimatePresence } from 'motion/react';
import { ShieldCheck, ShieldQuestion, Zap } from 'lucide-react';
import { cn } from '../../lib/utils';
import { ChevronDownIcon } from '../ui/AnimatedIcons';

export type ApprovalMode = 'ask' | 'auto' | 'full';

type Option = {
  value: ApprovalMode;
  label: string;
  hint: string;
  icon: React.ComponentType<{ size?: number; className?: string }>;
  chip: string;
  ring: string;
  text: string;
  selectedBg: string;
};

const ALL_OPTIONS: Option[] = [
  {
    value: 'ask',
    label: '逐次确认',
    hint: '需要审批的工具每次都问你',
    icon: ShieldQuestion,
    chip: 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-300',
    ring: 'ring-amber-200 dark:ring-amber-500/40',
    text: 'text-amber-700 dark:text-amber-300',
    selectedBg: 'bg-amber-100/70 dark:bg-amber-500/20',
  },
  {
    value: 'auto',
    label: '自动放行（只读）',
    hint: '查询类自动执行，写操作仍需确认',
    icon: ShieldCheck,
    chip: 'bg-emerald-100 dark:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300',
    ring: 'ring-emerald-200 dark:ring-emerald-500/40',
    text: 'text-emerald-700 dark:text-emerald-300',
    selectedBg: 'bg-emerald-100/70 dark:bg-emerald-500/20',
  },
  {
    value: 'full',
    label: '全部放行',
    hint: '所有工具自动执行（仅管理员）',
    icon: Zap,
    chip: 'bg-sky-100 dark:bg-sky-500/20 text-sky-700 dark:text-sky-300',
    ring: 'ring-sky-200 dark:ring-sky-500/40',
    text: 'text-sky-700 dark:text-sky-300',
    selectedBg: 'bg-sky-100/70 dark:bg-sky-500/20',
  },
];

export const ExecutionPolicyMenu: React.FC<{
  approvalMode: ApprovalMode;
  onApprovalModeChange: (mode: ApprovalMode) => void;
  isAdmin?: boolean;
  disabled?: boolean;
}> = ({ approvalMode, onApprovalModeChange, isAdmin = false, disabled = false }) => {
  const options = isAdmin ? ALL_OPTIONS : ALL_OPTIONS.filter((o) => o.value !== 'full');
  const current = options.find((o) => o.value === approvalMode) ?? options[1];
  const CurrentIcon = current.icon;
  const [open, setOpen] = React.useState(false);
  const menuRef = React.useRef<HTMLDivElement>(null);
  const listboxId = React.useId();

  React.useEffect(() => {
    if (!open) return;
    const onOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onOutside);
    return () => document.removeEventListener('mousedown', onOutside);
  }, [open]);

  return (
    <div className="relative shrink-0" ref={menuRef}>
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        aria-label={`执行策略：${current.label}`}
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-controls={listboxId}
        className={cn(
          'aos-glass-surface flex h-9 items-center gap-1.5 rounded-full px-2.5 text-[11px] font-semibold transition-all active:scale-95',
          'text-[var(--muted-foreground)] hover:text-[var(--foreground)]',
          disabled && 'cursor-not-allowed opacity-50',
        )}
      >
        <span className={cn('flex h-5 w-5 shrink-0 items-center justify-center rounded-md', current.chip)}>
          <CurrentIcon size={12} />
        </span>
        <span className="hidden lg:inline">{current.label}</span>
        <ChevronDownIcon size={12} className={cn('transition-transform', open && 'rotate-180')} />
      </button>

      <AnimatePresence>
        {open && (
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 8 }}
            className="absolute bottom-full right-0 z-40 mb-1.5 w-56 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-1.5 shadow-2xl"
            id={listboxId}
            role="listbox"
          >
            <div className="mb-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2.5 py-1.5 text-[11px] font-semibold text-[var(--foreground)]">
              审批档位
            </div>
            {options.map((option) => {
              const Icon = option.icon;
              const isSelected = approvalMode === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => {
                    onApprovalModeChange(option.value);
                    setOpen(false); // 单选，选完即收
                  }}
                  className={cn(
                    'mb-0.5 flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-all last:mb-0',
                    'hover:bg-[var(--surface-2)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
                    isSelected ? `${option.selectedBg} ring-1 ${option.ring}` : '',
                  )}
                >
                  <span className={cn('flex h-6 w-6 shrink-0 items-center justify-center rounded-md', option.chip)}>
                    <Icon size={14} />
                  </span>
                  <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span className={cn('truncate text-xs font-semibold', isSelected ? option.text : 'text-[var(--foreground)]')}>
                      {option.label}
                    </span>
                    <span className="text-[10px] leading-tight text-[var(--muted-foreground)]">
                      {option.hint}
                    </span>
                  </span>
                </button>
              );
            })}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
};
