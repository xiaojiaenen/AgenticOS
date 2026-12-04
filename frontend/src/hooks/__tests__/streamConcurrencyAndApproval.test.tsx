import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { createRoot, type Root } from 'react-dom/client';
import { act } from 'react';
import { PendingApprovalPanel } from '../../components/chat/PendingApprovalPanel';
import type { Message, Session, ToolCall } from '../../types';
import { useActivityNoticeStore } from '../../stores/activityStores';

const mockState = vi.hoisted(() => ({
  calls: [] as Array<{
    text: string;
    callbacks: {
      onDelta?: (delta: string, fullText: string) => void;
      onSessionState?: (s: Record<string, unknown>) => void;
    };
    sessionId?: string | null;
    resolve: () => void;
  }>,
}));

vi.mock('../../services/authService', () => ({
  getStoredUser: () => null,
}));

vi.mock('../../services/agentService', () => ({
  sendMessageStream: vi.fn(
    (
      text: string,
      options: {
        sessionId?: string | null;
        onDelta?: (delta: string, fullText: string) => void;
        onSessionState?: (s: Record<string, unknown>) => void;
      },
    ) =>
      new Promise<{ finishReason: string }>((resolve) => {
        mockState.calls.push({
          text,
          sessionId: options.sessionId,
          callbacks: {
            onDelta: options.onDelta,
            onSessionState: options.onSessionState,
          },
          resolve: () => resolve({ finishReason: 'stop' }),
        });
      }),
  ),
  submitApprovalDecision: vi.fn(),
  submitUserDecision: vi.fn(),
  submitApiApproval: vi.fn(),
  getSessionMessages: vi.fn(async () => []),
  getSessionArtifacts: vi.fn(async () => ({})),
  listSessions: vi.fn(async () => []),
  deleteSession: vi.fn(async () => true),
}));

import { useChatStream } from '../useChatStream';

type Hook = ReturnType<typeof useChatStream>;

describe('并发流隔离、会话重命名与审批失败解锁', () => {
  let container: HTMLElement;
  let root: Root;

  beforeEach(() => {
    mockState.calls.length = 0;
    useActivityNoticeStore.getState().clear();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
  });

  it('PendingApprovalPanel 在回调返回 Promise<false> 时自动解锁按钮', async () => {
    const tool: ToolCall = {
      id: 'tc-err',
      name: 'write_file',
      status: 'approval_required',
      approvalId: 'appr-err',
      result: '{"path":"a.txt"}',
    };
    const onDecision = vi.fn(async () => false);

    await act(async () => {
      root.render(<PendingApprovalPanel approvals={[tool]} onDecision={onDecision} />);
    });

    const approveBtn = container.querySelector('[aria-label="批准工具调用"]') as HTMLButtonElement;
    expect(approveBtn).toBeTruthy();
    expect(approveBtn.disabled).toBe(false);

    await act(async () => {
      approveBtn.click();
    });

    expect(onDecision).toHaveBeenCalledTimes(1);
    const refreshedBtn = container.querySelector('[aria-label="批准工具调用"]') as HTMLButtonElement;
    expect(refreshedBtn.disabled).toBe(false);
  });

  it('两个会话并发流式输出时 Delta 互不串话，且 onSessionState 可重命名目标会话', async () => {
    let sessionsState: Session[] = [
      { id: 'sess-1', title: 'S1', mode: 'general', messages: [], updatedAt: Date.now() },
      { id: 'sess-2', title: 'S2', mode: 'general', messages: [], updatedAt: Date.now() },
    ];
    let currentId: string | null = 'sess-1';
    let hookRef!: Hook;

    const setSessions = (updater: Session[] | ((prev: Session[]) => Session[])) => {
      sessionsState = typeof updater === 'function' ? updater(sessionsState) : updater;
    };

    function Harness({ curId }: { curId: string }) {
      const h = useChatStream({
        currentSessionId: curId,
        currentSession: sessionsState.find((s) => s.id === curId) ?? null,
        chatMode: 'general',
        approvalMode: 'auto',
        selectedAgentProfileId: null,
        selectedAgent: null,
        sessions: sessionsState,
        setSessions,
        setCurrentSessionId: (next) => {
          currentId = typeof next === 'function' ? next(currentId) : next;
        },
        applySessionState: (targetId, state) => {
          const nextSid = (state as { session_id?: string }).session_id;
          if (nextSid && targetId && nextSid !== targetId) {
            sessionsState = sessionsState.map((s) => (s.id === targetId ? { ...s, id: nextSid } : s));
          }
        },
        setArtifact: () => {},
        setInputValue: () => {},
      });
      hookRef = h;
      return null;
    }

    await act(async () => {
      root.render(<Harness curId="sess-1" />);
    });
    await act(async () => {
      void hookRef.handleSend('first');
    });

    await act(async () => {
      currentId = 'sess-2';
      root.render(<Harness curId="sess-2" />);
    });
    await act(async () => {
      void hookRef.handleSend('second');
    });

    const deadline = Date.now() + 2000;
    while (mockState.calls.length < 2 && Date.now() < deadline) {
      await act(async () => {
        await new Promise((r) => setTimeout(r, 10));
      });
    }
    expect(mockState.calls).toHaveLength(2);

    await act(async () => {
      mockState.calls[0].callbacks.onDelta?.('hello-from-1', 'hello-from-1');
      mockState.calls[1].callbacks.onSessionState?.({ session_id: 'sess-2-renamed' });
      mockState.calls[1].callbacks.onDelta?.('hello-from-2', 'hello-from-2');
      await new Promise((r) => setTimeout(r, 60));
    });

    await vi.waitFor(() => {
      const s1 = sessionsState.find((s) => s.id === 'sess-1');
      const s2Renamed = sessionsState.find((s) => s.id === 'sess-2-renamed');
      expect(s1?.messages.some((m: Message) => (m.text ?? '').includes('hello-from-1'))).toBe(true);
      expect(s1?.messages.some((m: Message) => (m.text ?? '').includes('hello-from-2'))).toBe(false);
      expect(s2Renamed?.messages.some((m: Message) => (m.text ?? '').includes('hello-from-2'))).toBe(true);
    });

    await act(async () => {
      mockState.calls[0].resolve();
      mockState.calls[1].resolve();
      await new Promise((r) => setTimeout(r, 20));
    });
  });
});
