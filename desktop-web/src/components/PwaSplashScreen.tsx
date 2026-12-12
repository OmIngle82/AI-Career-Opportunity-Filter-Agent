"use client";

import { useEffect, useState } from "react";
import Image from "next/image";

const SPLASH_KEY = "ai_career_splash_shown_v1";

export function PwaSplashScreen() {
  const [visible, setVisible] = useState(true);
  const [fading, setFading] = useState(false);

  useEffect(() => {
    try {
      if (sessionStorage.getItem(SPLASH_KEY) === "1") {
        const hideNow = window.setTimeout(() => setVisible(false), 0);
        return () => window.clearTimeout(hideNow);
      }
      sessionStorage.setItem(SPLASH_KEY, "1");
    } catch {
      // ignore storage errors in restricted contexts
    }

    const fadeTimer = window.setTimeout(() => setFading(true), 850);
    const removeTimer = window.setTimeout(() => setVisible(false), 1250);
    return () => {
      window.clearTimeout(fadeTimer);
      window.clearTimeout(removeTimer);
    };
  }, []);

  if (!visible) return null;

  return (
    <div
      aria-hidden={fading}
      className={`fixed inset-0 z-[100] flex flex-col items-center justify-center bg-slate-50 dark:bg-slate-950 transition-all duration-380 ease-[cubic-bezier(0.22,1,0.36,1)] ${
        fading ? "opacity-0 scale-[1.02] pointer-events-none" : "opacity-100 scale-100"
      }`}
    >
      {/* Ambient gradient orbs */}
      <div className="pointer-events-none absolute inset-0 overflow-hidden">
        <div className="pwa-glow-orb absolute -top-24 left-1/2 -translate-x-1/2 w-[360px] h-[360px] rounded-full bg-indigo-500/20 dark:bg-indigo-500/25 blur-3xl" />
        <div className="pwa-glow-orb absolute -bottom-24 right-1/2 translate-x-1/2 w-[300px] h-[300px] rounded-full bg-cyan-500/15 dark:bg-cyan-500/20 blur-3xl" />
      </div>

      {/* Emblem with rotating radar sweep ring */}
      <div className="relative z-10 flex flex-col items-center gap-6 px-6 text-center">
        <div className="relative w-24 h-24 flex items-center justify-center">
          {/* Outer subtle track */}
          <div className="absolute inset-0 rounded-[28px] border border-slate-200/80 dark:border-slate-800/80" />
          {/* Animated conic sweep ring */}
          <div
            className="pwa-orbit-ring absolute -inset-[3px] rounded-full opacity-90"
            style={{
              background:
                "conic-gradient(from 0deg, transparent 0deg 250deg, rgba(99,102,241,0.85) 320deg, rgba(34,211,238,0.95) 360deg)",
              WebkitMask:
                "radial-gradient(farthest-side, transparent calc(100% - 2.5px), #000 calc(100% - 2px))",
              mask:
                "radial-gradient(farthest-side, transparent calc(100% - 2.5px), #000 calc(100% - 2px))",
            }}
          />
          {/* App Logo */}
          <div className="relative w-18 h-18 rounded-2xl bg-white dark:bg-slate-900 shadow-xl shadow-indigo-500/15 border border-slate-200/70 dark:border-slate-800 flex items-center justify-center overflow-hidden">
            <Image
              src="/logo.svg"
              alt="AI Career Filter"
              width={56}
              height={56}
              className="w-14 h-14 object-contain"
              priority
            />
          </div>
        </div>

        {/* Title & Tagline */}
        <div className="space-y-1.5">
          <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight bg-gradient-to-r from-indigo-500 via-violet-500 to-cyan-500 bg-clip-text text-transparent">
            AI Career Filter
          </h1>
          <p className="text-xs sm:text-sm font-medium text-slate-500 dark:text-slate-400">
            Student Job &amp; Exam Radar
          </p>
        </div>

        {/* Shimmer progress rail */}
        <div className="w-40 h-1 rounded-full bg-slate-200/90 dark:bg-slate-800/90 overflow-hidden">
          <div className="pwa-shimmer-bar h-full w-1/2 rounded-full bg-gradient-to-r from-indigo-500 via-violet-500 to-cyan-400" />
        </div>
      </div>
    </div>
  );
}
