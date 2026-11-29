"use client";

import { useState } from "react";
import { captureManualOpportunity, Opportunity } from "@/lib/api";
import { X, Plus, Loader2, Link2, FileText } from "lucide-react";
import { toast } from "sonner";

interface Props {
  isOpen: boolean;
  onClose: () => void;
  onCaptured: (opp: Opportunity) => void;
}

export default function AddJobModal({ isOpen, onClose, onCaptured }: Props) {
  const [url, setUrl] = useState("");
  const [rawText, setRawText] = useState("");
  const [loading, setLoading] = useState(false);

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim() && !rawText.trim()) {
      toast.error("Paste a job URL or description first.");
      return;
    }

    setLoading(true);
    try {
      const res = await captureManualOpportunity({
        url: url.trim() || undefined,
        raw_text: rawText.trim() || undefined,
      });
      const score = res.opportunity?.match_score ?? 0;
      const title = res.opportunity?.title || "Opportunity";
      toast.success(`Added "${title}" (${score}/100 match)`);
      onCaptured(res.opportunity);
      setUrl("");
      setRawText("");
      onClose();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to capture job";
      toast.error(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-3 sm:p-4">
      <div className="bg-white dark:bg-slate-900 rounded-2xl shadow-lg border border-slate-100 dark:border-slate-800 w-full max-w-lg p-5 sm:p-6 relative max-h-[90vh] overflow-y-auto">
        <button
          onClick={onClose}
          className="absolute top-4 right-4 text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 transition-colors"
          aria-label="Close"
        >
          <X className="w-5 h-5" />
        </button>

        <h2 className="text-xl font-bold text-slate-900 dark:text-slate-100 mb-1">Add &amp; Score Job</h2>
        <p className="text-xs text-slate-500 dark:text-slate-400 mb-5">
          Paste any job link or description. We&apos;ll score it against your resume and save it to your Inbox.
        </p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="flex items-center gap-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 mb-1">
              <Link2 className="w-3.5 h-3.5 text-indigo-500" />
              Job URL <span className="text-xs text-slate-400 font-normal">(optional if text provided)</span>
            </label>
            <input
              type="url"
              placeholder="https://www.linkedin.com/jobs/view/..."
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 text-slate-900 dark:text-slate-100 placeholder-slate-400"
            />
          </div>

          <div>
            <label className="flex items-center gap-1.5 text-sm font-medium text-slate-700 dark:text-slate-300 mb-1">
              <FileText className="w-3.5 h-3.5 text-indigo-500" />
              Job Description / Notes <span className="text-xs text-slate-400 font-normal">(recommended for LinkedIn/gated links)</span>
            </label>
            <textarea
              rows={5}
              placeholder="Paste role title, company, requirements, or stipend details..."
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
              className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 text-slate-900 dark:text-slate-100 placeholder-slate-400 resize-y"
            />
          </div>

          <button
            type="submit"
            disabled={loading || (!url.trim() && !rawText.trim())}
            className="w-full flex items-center justify-center gap-2 bg-indigo-600 hover:bg-indigo-500 text-white font-semibold py-2.5 rounded-xl transition-colors disabled:opacity-50 text-sm"
          >
            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Plus className="w-4 h-4" />}
            {loading ? "Scoring & Saving..." : "Score & Save to Inbox"}
          </button>
        </form>
      </div>
    </div>
  );
}
