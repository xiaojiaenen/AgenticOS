import { useState, useRef, useCallback } from 'react';

export function useChatScroll() {
  const [isUserScrolledUp, setIsUserScrolledUp] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const lastScrollTopRef = useRef<number>(0);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'smooth') => {
    if (!scrollRef.current) return;
    scrollRef.current.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior,
    });
  }, []);

  const handleJumpToBottom = useCallback(() => {
    setIsUserScrolledUp(false);
    scrollToBottom('smooth');
  }, [scrollToBottom]);

  const handleScroll = useCallback(() => {
    if (!scrollRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = scrollRef.current;
    const distFromBottom = scrollHeight - scrollTop - clientHeight;
    const scrolledUpDelta = lastScrollTopRef.current - scrollTop;
    lastScrollTopRef.current = scrollTop;

    if (distFromBottom <= 24) {
      setIsUserScrolledUp(false);
    } else if (scrolledUpDelta > 4 || distFromBottom > 120) {
      setIsUserScrolledUp(true);
    }
  }, []);

  return {
    scrollRef,
    messagesEndRef,
    isUserScrolledUp,
    setIsUserScrolledUp,
    scrollToBottom,
    handleJumpToBottom,
    handleScroll,
  };
}
