import React, { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Square, Wand2, Undo2 } from 'lucide-react';
import { toast } from 'sonner';
import { apiFetch } from '../../services/apiClient';
import { AgentProfile } from '../../services/agentProfileService';
import { cn } from '../../lib/utils';
import { AgentSelector } from '../ui/AgentSelector';
import { PaperclipIcon, SendIcon } from '../ui/AnimatedIcons';
import { useInputSuggest } from '../../hooks/useInputSuggest';
import { ExecutionPolicyMenu } from './ExecutionPolicyMenu';
import { VisualStylePicker } from '../ppt/VisualStylePicker';
import { polishPrompt } from '../../services/agentService';

interface ChatInputProps {
  value: string;
  onChange: (val: string) => void;
  /** 返回 false 表示发送失败，调用方应保留待发送内容（如附件） */
  onSend: (text: string, files?: File[]) => void | Promise<void | boolean>;
  onStop?: () => void;
  isLoading: boolean;
  className?: string;
  placeholder?: string;
  chatMode: 'general' | 'ppt' | 'website' | 'email' | 'bigdata' | 'office';
  setChatMode: (mode: 'general' | 'ppt' | 'website' | 'email' | 'bigdata' | 'office') => void;
  /** PPT 视觉风格（与配色主题正交，仅 ppt 模式显示选择器） */
  visualStyle?: string;
  setVisualStyle?: (style: string) => void;
  agentProfiles?: AgentProfile[];
  selectedAgentProfileId?: number | null;
  onAgentProfileChange?: (profile: AgentProfile | null) => void;
  isModeLocked?: boolean;
  /** 会话级审批模式 */
  approvalMode?: 'ask' | 'auto' | 'full';
  onApprovalModeChange?: (mode: 'ask' | 'auto' | 'full') => void;
  isAdmin?: boolean;
}

export interface ChatInputHandle {
  addFiles: (newFiles: File[]) => void;
}

export const ChatInput = forwardRef<ChatInputHandle, ChatInputProps>(({
  value,
  onChange,
  onSend,
  onStop,
  isLoading,
  className,
  placeholder = '输入你想聊的内容...',
  chatMode,
  setChatMode,
  visualStyle = '',
  setVisualStyle = () => undefined,
  agentProfiles = [],
  selectedAgentProfileId,
  onAgentProfileChange,
  isModeLocked = false,
  approvalMode = 'ask',
  onApprovalModeChange,
  isAdmin = false,
}, ref) => {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [previews, setPreviews] = useState<string[]>([]);
  const { suggestion, onChange: suggestOnChange, accept, dismiss } = useInputSuggest();  useImperativeHandle(ref, () => ({
    addFiles: (newFiles: File[]) => setFiles((prev) => [...prev, ...newFiles]),
  }));

  useEffect(() => {
    if (!textareaRef.current) return;
    textareaRef.current.style.height = 'auto';
    textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 200)}px`;
  }, [value]);

  useEffect(() => {
    const nextPreviews = files.map((file) => (file.type.startsWith('image/') ? URL.createObjectURL(file) : ''));
    setPreviews(nextPreviews);
    return () => nextPreviews.forEach((url) => { if (url) URL.revokeObjectURL(url); });
  }, [files]);

  const handleInternalSend = React.useCallback(async () => {
    if ((!value.trim() && files.length === 0) || isLoading) return;
    try {
      // onSend 返回 false 表示发送失败（如附件上传出错）：保留附件便于重试，
      // 不再无条件清空 —— 此前失败后用户必须重新逐个选择文件
      const result = await onSend(value, files);
      if (result !== false) setFiles([]);
    } catch {
      // 防御：onSend 同步抛错时同样保留附件
    }
  }, [files, isLoading, onSend, value]);

  // ── 提示词润色 ──
  // idle：显示「润色」；loading：转圈（点击=取消）；polished：显示「取消润色」还原原文
  const [polishState, setPolishState] = useState<'idle' | 'loading' | 'polished'>('idle');
  const polishOriginalRef = useRef<string>('');
  const polishedRef = useRef<string>('');
  const polishAbortRef = useRef<AbortController | null>(null);

  // 文本被手动改动后不再处于「已润色」状态，避免取消按钮还原到过期原文
  useEffect(() => {
    if (polishState === 'polished' && value !== polishedRef.current) {
      setPolishState('idle');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  useEffect(() => () => polishAbortRef.current?.abort(), []);

  const handlePolish = React.useCallback(async () => {
    const raw = value.trim();
    if (!raw || isLoading) return;

    // 二次点击 = 取消润色
    if (polishState === 'loading') {
      polishAbortRef.current?.abort();
      // 必须重置状态：否则按钮永远显示"润色中"转圈，润色功能对该输入框永久失效
      setPolishState('idle');
      toast('已取消润色');
      return;
    }
    if (polishState === 'polished') {
      onChange(polishOriginalRef.current);
      setPolishState('idle');
      return;
    }

    polishOriginalRef.current = raw;
    const controller = new AbortController();
    polishAbortRef.current = controller;
    setPolishState('loading');
    try {
      const result = await polishPrompt(raw, controller.signal);
      if (controller.signal.aborted) {
        setPolishState('idle');
        return;
      }
      if (!result.polished || !result.changed) {
        toast('提示词已经足够清晰，无需润色');
        setPolishState('idle');
        return;
      }
      polishedRef.current = result.polished;
      onChange(result.polished);
      setPolishState('polished');
      toast('已润色，可点「取消润色」还原');
    } catch (error) {
      if (controller.signal.aborted) {
        setPolishState('idle');
        return;
      }
      console.error('polish prompt failed:', error);
      toast.error('润色失败，已保留原文');
      setPolishState('idle');
    } finally {
      if (polishAbortRef.current === controller) polishAbortRef.current = null;
    }
  }, [isLoading, onChange, polishState, value]);

  const handleChange = React.useCallback((e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value;
    onChange(val);
    suggestOnChange(val);
  }, [onChange, suggestOnChange]);

  const handleKeyDown = React.useCallback((e: React.KeyboardEvent) => {
    const nativeEvent = e.nativeEvent as KeyboardEvent;
    if (nativeEvent.isComposing || e.key === 'Process') return;

    // Tab 接受补全建议（编辑器通用交互，同 Copilot）；Shift+Tab 始终放行，
    // 保证键盘用户能随时把焦点移出输入框，避免焦点陷阱
    if (e.key === 'Tab' && !e.shiftKey) {
      const currentSuggestion = suggestion;
      if (currentSuggestion) {
        e.preventDefault();
        e.stopPropagation();
        const accepted = accept();
        onChange(accepted);
        return;
      }
    }

    // Esc 关闭建议
    if (e.key === 'Escape' && suggestion) {
      e.preventDefault();
      dismiss();
      return;
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleInternalSend();
    }
  }, [handleInternalSend, suggestion, accept, dismiss, onChange]);

  // 模型视觉能力：进入页面探测一次。不支持视觉时图片被拒收并提示，
  // 而不是发出去之后模型只能看到一个路径字符串（用户报障过这条链路）。
  const visionCapableRef = React.useRef<boolean | null>(null);
  React.useEffect(() => {
    let cancelled = false;
    apiFetch<{ vision: boolean }>('/api/v1/agent/capabilities', {}, '能力查询失败')
      .then((d) => { if (!cancelled) visionCapableRef.current = !!d.vision; })
      .catch(() => { /* 探测失败不拦截上传：后端仍有兜底说明 */ });
    return () => { cancelled = true; };
  }, []);

  const addFiles = React.useCallback((incoming: FileList | File[]) => {
    const MAX_FILE_BYTES = 50 * 1024 * 1024;
    const rawList = Array.from(incoming);
    const list = rawList.filter((f) => {
      if (f.size > MAX_FILE_BYTES) {
        toast.warning(`文件 ${f.name} 超过 50MB 限制，已跳过`);
        return false;
      }
      return true;
    });
    if (list.length === 0) return;
    const images = list.filter((f) => f.type.startsWith('image/'));
    if (images.length > 0 && visionCapableRef.current === false) {
      toast.warning('当前模型不支持识别图片，已跳过图片附件');
      const rest = list.filter((f) => !f.type.startsWith('image/'));
      if (rest.length > 0) setFiles((prev) => [...prev, ...rest]);
      return;
    }
    setFiles((prev) => [...prev, ...list]);
  }, []);

  const handlePaste = React.useCallback((e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const clipboardFiles: File[] = [];
    if (e.clipboardData?.items) {
      for (const item of Array.from(e.clipboardData.items)) {
        if (item.kind === 'file') {
          const f = item.getAsFile();
          if (f) clipboardFiles.push(f);
        }
      }
    } else if (e.clipboardData?.files?.length) {
      clipboardFiles.push(...Array.from(e.clipboardData.files));
    }
    if (clipboardFiles.length > 0) {
      addFiles(clipboardFiles);
    }
  }, [addFiles]);

  const handleFileChange = React.useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files) addFiles(e.target.files);
    // 重置 input value，否则同一文件再次选择不会触发 onChange
    e.target.value = '';
  }, [addFiles]);

  const handleDragOver = React.useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(true);
  }, []);

  const handleDragLeave = React.useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
  }, []);

  const handleDrop = React.useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      addFiles(e.dataTransfer.files);
    }
  }, [addFiles]);

  const removeFile = React.useCallback((index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index));
  }, []);

  // 可选智能体：过滤掉「别人上架的、但自己没安装」的 —— 那类应该先去商店安装。
  //
  // `listed` 的语义是「是否上架到商店供他人安装」，**不是**「是否可用」。
  // 内置智能体（如网站工程师）即便没上架，用户也应该能用它 —— 管理员手动
  // 上架前自己先试是正常流程。按 listed 一刀切会让「下架」变成「禁用」。
  const selectableAgents = agentProfiles.filter(
    (agent) => agent.listed !== false || agent.is_builtin,
  );

  return (
    <div
      className={cn('relative flex flex-col gap-2 p-2', isDragging && 'rounded-3xl bg-[var(--surface-2)] ring-2 ring-[var(--ring)] ring-dashed', className)}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      <AnimatePresence>
        {files.length > 0 && (
          <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 10 }} className="mb-1 flex flex-wrap gap-3 px-2">
            {files.map((file, idx) => (
              <motion.div layout key={`${file.name}-${idx}`} className={cn(
                "group relative h-16 w-16 overflow-hidden rounded-xl border shadow-sm",
                "border-[var(--border-subtle)] bg-[var(--surface-1)] border shadow-sm"
              )}>
                {previews[idx] ? (
                  <img src={previews[idx]} alt="preview" loading="lazy" className="h-full w-full object-cover" />
                ) : (
                  <div className="flex h-full w-full flex-col items-center justify-center bg-[var(--surface-2)] p-1 text-center text-[8px]">
                    <PaperclipIcon size={12} className="mb-1 text-[var(--muted-foreground)]" />
                    <span className="w-full truncate">{file.name.split('.').pop()?.toUpperCase()}</span>
                  </div>
                )}
                <button
                  onClick={() => removeFile(idx)}
                  className="absolute -right-1 -top-1 scale-75 rounded-full bg-rose-500 p-1 text-white shadow-sm transition-opacity hover:bg-rose-600 md:opacity-0 md:group-hover:opacity-100 focus-visible:opacity-100"
                  aria-label="移除文件"
                >
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3"><path d="M18 6L6 18M6 6l12 12" /></svg>
                </button>
              </motion.div>
            ))}
          </motion.div>
        )}
      </AnimatePresence>

      <input type="file" multiple ref={fileInputRef} onChange={handleFileChange} className="hidden" accept=".pdf,.doc,.docx,.ppt,.pptx,.xls,.xlsx,.csv,.txt,.md,.py,.js,.ts,.tsx,.jsx,.json,.yaml,.yml,.xml,.html,.css,.svg,.java,.c,.cpp,.h,.rs,.go,.rb,.php,.sql,.sh,.bat,.ps1,.zip,.epub,.rtf,.odt,.ods,.odp,image/*" />

            <div className="aos-composer-glass relative flex flex-wrap items-end gap-y-1 rounded-[2rem] p-2 px-3">
        <button
          onClick={() => fileInputRef.current?.click()}
          disabled={isLoading}
          className="flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--surface-1)] hover:text-[var(--foreground)] active:scale-90 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]"
          title="上传文件"
          aria-label="上传文件"
        >
          <PaperclipIcon size={20} />
        </button>

        <div className="relative ml-1 flex h-11 items-center">
          <AgentSelector
            agents={selectableAgents}
            selectedId={selectedAgentProfileId ?? null}
            onSelect={(agent) => {
              onAgentProfileChange?.(agent);
              setChatMode(agent.response_mode as 'general' | 'ppt' | 'website' | 'email' | 'bigdata' | 'office');
            }}
            variant="compact"
            disabled={isModeLocked}
          />
        </div>

        {/* PPT 模式：视觉风格选择（与配色主题正交，只影响下次生成）。
            放在工具栏而非输入框上方 —— 它是「下一轮生成用什么形态」的设定，
            与智能体 / 执行策略同属「这轮怎么跑」的配置。 */}
        {chatMode === 'ppt' && (
          <div className="ml-1 flex h-11 items-center">
            <VisualStylePicker value={visualStyle} onChange={setVisualStyle} />
          </div>
        )}

        {onApprovalModeChange && (
          <div className="ml-1 flex h-11 items-center">
            <ExecutionPolicyMenu
              approvalMode={approvalMode}
              onApprovalModeChange={onApprovalModeChange}
              isAdmin={isAdmin}
              disabled={isLoading}
            />
          </div>
        )}

        <div className="relative min-w-0 flex-auto max-h-[200px]">
          {suggestion && value && (
            <div
              className="pointer-events-none absolute inset-0 py-2.5 pl-1 pr-3 leading-relaxed tracking-tight whitespace-pre-wrap overflow-hidden"
              aria-hidden="true"
            >
              <span className="text-transparent">{value}</span>
              <span className="text-[var(--muted-foreground)] opacity-50">{suggestion.slice(value.length)}</span>
            </div>
          )}
          <textarea
            aria-label="输入消息"
            ref={textareaRef}
            value={value}
            onChange={handleChange}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            placeholder={isDragging ? '把文件拖到这里...' : placeholder}
            className="block max-h-[200px] w-full resize-none bg-transparent py-2.5 pl-1 pr-3 leading-relaxed tracking-tight text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
            rows={1}
          />
        </div>
        {/* 润色按钮：发送按钮左侧；润色中点击=取消，已润色时点击=还原原文 */}
        {!isLoading && (
          <button
            type="button"
            onClick={handlePolish}
            disabled={!value.trim()}
            className={cn(
              'group mb-1 ml-1 flex h-10 flex-shrink-0 items-center gap-1.5 rounded-full px-2.5 sm:px-3 text-[11px] font-semibold transition-all duration-300 active:scale-95',
              polishState === 'polished'
                ? 'bg-amber-100 text-amber-800 hover:bg-amber-200 dark:bg-amber-500/20 dark:text-amber-200'
                : value.trim()
                  ? 'bg-[var(--surface-2)] text-[var(--muted-foreground)] hover:bg-brand-50 hover:text-[var(--foreground)]'
                  : 'cursor-not-allowed bg-[var(--surface-2)] text-[var(--muted-foreground)] opacity-40',
            )}
            title={polishState === 'polished' ? '取消润色并还原原文' : polishState === 'loading' ? '正在润色，点击可取消' : '润色提示词（分析意图并优化表达）'}
            aria-label={polishState === 'polished' ? '取消润色' : polishState === 'loading' ? '取消润色' : '润色提示词'}
          >
            {polishState === 'loading' ? (
              <svg width="15" height="15" viewBox="0 0 24 24" className="animate-spin" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"><path d="M21 12a9 9 0 1 1-6.219-8.56" /></svg>
            ) : polishState === 'polished' ? (
              <Undo2 size={15} />
            ) : (
              <Wand2 size={15} className="transition-transform group-hover:rotate-12" />
            )}
            <span className="hidden sm:inline">
              {polishState === 'loading' ? '润色中' : polishState === 'polished' ? '取消润色' : '润色'}
            </span>
          </button>
        )}
        {isLoading ? (
          <button
            type="button"
            onClick={onStop}
            className="group ml-1 flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-full bg-[var(--primary)] text-[var(--primary-foreground)] shadow-md transition-all duration-300 hover:scale-105 hover:opacity-90 active:scale-95 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]"
            title="停止当前回复"
            aria-label="停止当前回复"
          >
            <Square size={15} strokeWidth={2.8} fill="currentColor" className="transition-transform group-hover:scale-110" />
          </button>
        ) : (
          <button
            type="button"
            onClick={() => void handleInternalSend()}
            disabled={!value.trim() && files.length === 0}
            className={cn(
              'group ml-1 flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-full transition-all duration-300 focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-[var(--ring-halo)] focus-visible:ring-[var(--ring)]',
              value.trim() || files.length > 0
                ? 'bg-[var(--primary)] text-[var(--primary-foreground)] shadow-md hover:scale-105 hover:opacity-90 active:scale-95'
                : 'bg-[var(--muted)] text-[var(--muted-foreground)] opacity-60',
            )}
            title="发送"
            aria-label="发送"
          >
            <SendIcon size={18} className="transition-transform group-hover:-translate-y-0.5 group-hover:scale-110" />
          </button>
        )}
      </div>
    </div>
  );
});