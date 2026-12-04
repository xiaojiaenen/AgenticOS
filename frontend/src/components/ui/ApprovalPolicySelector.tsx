/**
 * 审批档位选择器（首页 Composer 用）。
 *
 * 视觉刻意与同排的 AgentSelector 保持一致：自绘 motion 下拉（rounded-2xl /
 * 不透明 surface-1 / 图标 chip / 选中态 ring / 箭头旋转），而不是 shadcn
 * Popover —— 两者放在同一行时，任何圆角、背景、选中态的差异都会很明显。
 */
import React, { useState, useRef, useEffect } from 'react';
import { motion, AnimatePresence } from 'motion/react';
import { ShieldQuestion, ShieldCheck, Zap } from 'lucide-react';
import { cn } from '../../lib/utils';
import { ChevronDownIcon } from './AnimatedIcons';

export type ApprovalMode = 'ask' | 'auto' | 'full';

type Option = {
  value: ApprovalMode;
  label: string;
  hint: string;
  icon: React.ComponentType<{ size?: number; className?: string }>;
  /** 图标 chip 的配色，与 AgentSelector 的 MODE_STYLES 同一套语义 */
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

export const ApprovalPolicySelector: React.FC<{
  value: ApprovalMode;
  onChange: (mode: ApprovalMode) => void;
  isAdmin?: boolean;
  placement?: 'top' | 'bottom';
}> = ({ value, onChange, isAdmin = false, placement = 'bottom' }) => {
  const options = isAdmin ? ALL_OPTIONS : ALL_OPTIONS.filter((o) => o.value !== 'full');
  const current = options.find((o) => o.value === value) ?? options[1];
  const [showMenu, setShowMenu] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const listboxId = React.useId();

  useEffect(() => {
    if (!showMenu) return;
    const onOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setShowMenu(false);
    };
    document.addEventListener('mousedown', onOutside);
    return () => document.removeEventListener('mousedown', onOutside);
  }, [showMenu]);

  const CurrentIcon = current.icon;

  return (
    <div className="relative" ref={menuRef}>
      <button
        type="button"
        onClick={() => setShowMenu((v) => !v)}
        className="aos-glass-surface flex items-center gap-1.5 rounded-full px-2.5 py-1.5 text-xs font-medium text-[var(--foreground)] transition-all hover:border-[var(--primary)]/35 active:scale-95 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]"
        title="选择审批档位"
        role="combobox"
        aria-expanded={showMenu}
        aria-haspopup="listbox"
        aria-controls={listboxId}
        aria-label={`当前审批档位：${current.label}`}
      >
        <span className={cn('flex h-5 w-5 items-center justify-center rounded-md', current.chip)}>
          <CurrentIcon size={12} />
        </span>
        审批: {current.label}
        <ChevronDownIcon size={12} className={cn('transition-transform', showMenu && 'rotate-180')} />
      </button>

      <AnimatePresence>
        {showMenu && (
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: placement === 'bottom' ? -8 : 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: placement === 'bottom' ? -8 : 8 }}
            className={cn(
              'absolute left-0 z-40 w-56 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-1)] p-1.5 shadow-2xl',
              placement === 'bottom' ? 'top-full mt-1.5' : 'bottom-full mb-1.5',
            )}
            id={listboxId}
            role="listbox"
          >
            <div className="mb-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-2)] px-2.5 py-1.5 text-[11px] font-semibold text-[var(--foreground)]">
              审批档位
            </div>
            {options.map((option) => {
              const Icon = option.icon;
              const isSelected = value === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => {
                    onChange(option.value);
                    setShowMenu(false);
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
