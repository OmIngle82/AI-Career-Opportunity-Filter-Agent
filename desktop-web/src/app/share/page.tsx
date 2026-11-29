"use client";

import { Suspense, useEffect, useRef } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Loader2, Sparkles } from "lucide-react";
import { toast } from "sonner";
import { captureManualOpportunity } from "@/lib/api";
import { useAuth } from "@/lib/AuthContext";

function ShareHandler() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const { isAuthenticated, isLoading } = useAuth();
  const submittedRef = useRef(false);

  useEffect(() => {
    if (isLoading) return;

    const queryTitle = searchParams.get("title") || "";
    const queryText = searchParams.get("text") || "";
    const queryUrl = searchParams.get("url") || "";

    let payload = { title: queryTitle, text: queryText, url: queryUrl };
    const stashed = sessionStorage.getItem("pending_share_job");
    if (!payload.title && !payload.text && !payload.url && stashed) {
      try {
        payload = JSON.parse(stashed);
      } catch {
        // ignore invalid stash
      }
    }

    if (!isAuthenticated) {
      if (payload.title || payload.text || payload.url) {
        sessionStorage.setItem("pending_share_job", JSON.stringify(payload));
      }
      router.replace("/login");
      return;
    }

    if (submittedRef.current) return;
    submittedRef.current = true;
    sessionStorage.removeItem("pending_share_job");

    const combinedText = [payload.title, payload.text].filter(Boolean).join("\n").trim();
    if (!payload.url && !combinedText) {
      toast.info("Nothing shared to capture.");
      router.replace("/");
      return;
    }

    captureManualOpportunity({
      url: payload.url || undefined,
      raw_text: combinedText || undefined,
    })
      .then((res) => {
        const score = res.opportunity?.match_score ?? 0;
        const title = res.opportunity?.title || "Opportunity";
        toast.success(`Captured "${title}" (${score}/100 match)`);
      })
      .catch((err: unknown) => {
        const msg = err instanceof Error ? err.message : "Could not capture shared job";
        toast.error(msg);
      })
      .finally(() => {
        router.replace("/");
      });
  }, [isAuthenticated, isLoading, router, searchParams]);

  return (
    <div className="min-h-screen flex flex-col items-center justify-center bg-slate-50 dark:bg-slate-950 px-4 text-center">
      <div className="p-6 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 shadow-lg max-w-sm w-full space-y-3">
        <div className="w-12 h-12 rounded-xl bg-indigo-50 dark:bg-indigo-950/60 text-indigo-600 dark:text-indigo-400 flex items-center justify-center mx-auto">
          <Sparkles className="w-6 h-6" />
        </div>
        <h1 className="text-lg font-bold text-slate-900 dark:text-slate-100">Capturing Opportunity...</h1>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          Scoring the shared link against your resume and preferences.
        </p>
        <Loader2 className="w-5 h-5 animate-spin text-indigo-600 mx-auto" />
      </div>
    </div>
  );
}

export default function SharePage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen flex items-center justify-center bg-slate-50 dark:bg-slate-950">
          <Loader2 className="w-6 h-6 animate-spin text-indigo-600" />
        </div>
      }
    >
      <ShareHandler />
    </Suspense>
  );
}
