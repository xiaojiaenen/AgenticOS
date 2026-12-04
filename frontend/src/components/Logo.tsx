import { motion, useReducedMotion } from 'motion/react';
import { cn } from '../lib/utils';
import { MascotHappy } from './ui/AnimatedIcons';

export const Logo = ({ className, iconSize = 28, showText = true }: { className?: string; iconSize?: number; showText?: boolean }) => {
  const reducedMotion = useReducedMotion();
  return (
    <div className={cn("flex items-center gap-3 select-none group", className)}>
      <div className="relative">
        <motion.div
          animate={reducedMotion ? undefined : {
            scale: [1, 1.2, 1],
            opacity: [0.1, 0.3, 0.1],
          }}
          transition={reducedMotion ? undefined : { duration: 4, repeat: Infinity, ease: "easeInOut" }}
          className={cn("absolute inset-0 blur-xl rounded-full opacity-20", "bg-sky-400")}
        />
        <div className="relative z-10 transition-transform duration-200 group-hover:scale-110 group-active:scale-95">
          <MascotHappy size={iconSize} className={"text-[var(--foreground)]"} />
        </div>
      </div>

      {showText && (
        <div className="flex flex-col">
          <div className="relative overflow-hidden">
            <motion.span
              className="text-xl font-semibold tracking-tighter leading-none flex whitespace-nowrap"
            >
              {"Agentic".split("").map((char, i) => (
                <motion.span
                  key={i}
                  initial={reducedMotion ? false : { y: 20, opacity: 0 }}
                  animate={{ y: 0, opacity: 1 }}
                  transition={reducedMotion ? { duration: 0 } : { delay: i * 0.05, type: "spring", stiffness: 200 }}
                  className={"text-[var(--foreground)]"}
                >
                  {char}
                </motion.span>
              ))}
              {"OS".split("").map((char, i) => (
                <motion.span
                  key={i + 7}
                  initial={reducedMotion ? false : { y: 20, opacity: 0 }}
                  animate={{ y: 0, opacity: 1 }}
                  transition={reducedMotion ? { duration: 0 } : { delay: (i + 7) * 0.05, type: "spring", stiffness: 200 }}
                  className="bg-gradient-to-r from-sky-500 to-cyan-400 bg-clip-text text-transparent"
                >
                  {char}
                </motion.span>
              ))}
            </motion.span>
          </div>
        </div>
      )}
    </div>
  );
};
