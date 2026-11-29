"use client";

import { useTheme } from "next-themes";
import { useSyncExternalStore } from "react";
import { Moon, Sun } from "lucide-react";

const emptySubscribe = () => () => {};

type ViewTransitionDoc = Document & {
  startViewTransition?: (callback: () => void) => { finished: Promise<void> };
};

export function ThemeToggle() {
  const { setTheme, resolvedTheme } = useTheme();
  const mounted = useSyncExternalStore(emptySubscribe, () => true, () => false);

  if (!mounted) {
    return <div className="w-14 h-8 rounded-full bg-slate-200/60 dark:bg-slate-800/60" />;
  }

  const isDark = resolvedTheme === "dark";

  const handleToggle = () => {
    const nextTheme = isDark ? "light" : "dark";
    const doc = document as ViewTransitionDoc;
    if (typeof doc.startViewTransition === "function") {
      doc.startViewTransition(() => {
        setTheme(nextTheme);
      });
    } else {
      setTheme(nextTheme);
    }
  };

  return (
    <button
      type="button"
      role="switch"
      aria-checked={isDark}
      aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
      title={isDark ? "Switch to light mode" : "Switch to dark mode"}
      onClick={handleToggle}
      className={`relative inline-flex items-center w-14 h-8 p-1 rounded-full border shadow-xs cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 ${
        isDark
          ? "bg-slate-800 border-slate-700"
          : "bg-slate-200/80 border-slate-300/80"
      }`}
    >
      {/* Background track icons */}
      <span className="flex items-center justify-between w-full px-1 pointer-events-none">
        <Sun className={`w-3.5 h-3.5 ${isDark ? "text-slate-500" : "text-amber-500 opacity-0"}`} />
        <Moon className={`w-3.5 h-3.5 ${isDark ? "text-indigo-400 opacity-0" : "text-slate-500"}`} />
      </span>

      {/* Sliding thumb */}
      <span
        className={`absolute left-1 top-1 w-6 h-6 rounded-full flex items-center justify-center shadow-sm transition-transform duration-200 ease-out ${
          isDark
            ? "translate-x-6 bg-slate-950 text-indigo-400"
            : "translate-x-0 bg-white text-amber-500"
        }`}
      >
        {isDark ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
      </span>
    </button>
  );
}
