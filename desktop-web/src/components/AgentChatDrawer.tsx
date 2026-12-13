"use client";

import { useEffect, useRef, useState } from "react";
import {
  AgentConfirmationRequest,
  AgentMessage,
  AgentOppRef,
  AgentUiCommand,
  AgentStats,
  Opportunity,
  confirmAgentAction,
  fetchAgentHistory,
  fetchAgentStats,
  resetAgentChat,
  sendAgentChat,
  sendAgentFeedback,
  uploadAgentResume,
} from "@/lib/api";
import {
  Bot,
  X,
  Send,
  Loader2,
  RotateCcw,
  CheckCircle2,
  Sparkles,
  ArrowUpRight,
  Plus,
  FileUp,
  Layers,
  Search,
  ChevronDown,
  ChevronUp,
  AlertTriangle,
  ThumbsUp,
  ThumbsDown,
} from "lucide-react";
import { toast } from "sonner";

interface Props {
  isOpen: boolean;
  onClose: () => void;
  onUiCommands: (cmds: AgentUiCommand[]) => void;
  opportunities?: Opportunity[];
}

const STARTER_CHIPS = [
  "Top 5 briefing",
  "Which job should I apply to first?",
  "Search latest Pune Python internships",
  "Show my schedules",
  "Show my profile",
  "Mute bond",
];

const QUICK_ACTION_GROUPS: { label: string; items: string[] }[] = [
  {
    label: "Daily Focus",
    items: ["Top 5 briefing", "Which job should I apply to first?", "What's closing soonest", "Inbox stats"],
  },
  {
    label: "Search & Filters",
    items: ["Search latest Pune Python internships", "Show python jobs", "Show remote jobs", "Mute bond"],
  },
  {
    label: "Settings & Watchlist",
    items: ["Show my profile", "Show my sources", "Show my schedules", "Stop pinging me at night"],
  },
];

function renderInlineMarkdown(text: string, isUser: boolean): React.ReactNode[] {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`|https?:\/\/[^\s)>,]+|_[^_\n]+_|\*[^*\n]+\*)/g;
  const parts = text.split(tokenRe);
  return parts.map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={i} className="font-bold">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={i}
          className={`px-1 py-0.5 rounded text-[11px] font-mono ${
            isUser
              ? "bg-white/20 text-white"
              : "bg-slate-200/80 dark:bg-slate-700/80 text-indigo-700 dark:text-indigo-300"
          }`}
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (/^https?:\/\//.test(part)) {
      const cleanHref = part.replace(/[.,;]+$/, "");
      return (
        <a
          key={i}
          href={cleanHref}
          target="_blank"
          rel="noopener noreferrer"
          className={`underline underline-offset-2 break-all ${
            isUser
              ? "text-white hover:text-indigo-100"
              : "text-indigo-600 dark:text-indigo-400 hover:text-indigo-500"
          }`}
        >
          {cleanHref.replace(/^https?:\/\/(www\.)?/, "")}
        </a>
      );
    }
    if (
      ((part.startsWith("_") && part.endsWith("_")) ||
        (part.startsWith("*") && part.endsWith("*"))) &&
      part.length > 2
    ) {
      return (
        <em key={i} className="italic opacity-90">
          {part.slice(1, -1)}
        </em>
      );
    }
    return <span key={i}>{part}</span>;
  });
}

function FormattedMessage({ content, isUser }: { content: string; isUser: boolean }) {
  const lines = (content || "").split("\n");
  return (
    <div className="space-y-1">
      {lines.map((line, idx) => {
        const trimmed = line.trim();
        if (!trimmed) {
          return <div key={idx} className="h-1" />;
        }
        if (/^[-•]\s+/.test(trimmed)) {
          return (
            <div key={idx} className="flex items-start gap-1.5 pl-0.5">
              <span className={`mt-1.5 w-1 h-1 rounded-full shrink-0 ${isUser ? "bg-white/80" : "bg-indigo-500"}`} />
              <span className="min-w-0 leading-relaxed">
                {renderInlineMarkdown(trimmed.replace(/^[-•]\s+/, ""), isUser)}
              </span>
            </div>
          );
        }
        return (
          <p key={idx} className="leading-relaxed">
            {renderInlineMarkdown(line, isUser)}
          </p>
        );
      })}
    </div>
  );
}

export default function AgentChatDrawer({ isOpen, onClose, onUiCommands, opportunities = [] }: Props) {
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [thinkingStep, setThinkingStep] = useState(0);
  const [uploadingPdf, setUploadingPdf] = useState(false);
  const [showAttachMenu, setShowAttachMenu] = useState(false);
  const [showOppPicker, setShowOppPicker] = useState(false);
  const [showQuickHelp, setShowQuickHelp] = useState(false);
  const [oppSearch, setOppSearch] = useState("");
  const [attachedOpp, setAttachedOpp] = useState<Opportunity | null>(null);
  const [confirmingIdx, setConfirmingIdx] = useState<number | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [agentStats, setAgentStats] = useState<AgentStats | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const THINKING_STEPS = [
    "Checking local intent router...",
    "Connecting to Cloud AI (Gemini / Groq)...",
    "Scanning your profile & opportunities...",
    "Preparing your recommendations...",
  ];

  useEffect(() => {
    if (!loading) {
      return;
    }
    const timers = [
      window.setTimeout(() => setThinkingStep(1), 550),
      window.setTimeout(() => setThinkingStep(2), 2200),
      window.setTimeout(() => setThinkingStep(3), 4200),
    ];
    return () => {
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, [loading]);

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      fetchAgentHistory()
        .then((data) => {
          if (!cancelled) {
            setMessages(data.messages || []);
            setConversationId(data.conversation?.id ?? null);
          }
        })
        .catch(() => {
          // silent fallback for fresh chat
        })
        .finally(() => {
          if (!cancelled) setLoadingHistory(false);
        });
      fetchAgentStats()
        .then((st) => {
          if (!cancelled) setAgentStats(st);
        })
        .catch(() => {});
    }, 380);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [isOpen]);

  useEffect(() => {
    if (isOpen) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, loading, isOpen]);

  const handleSend = async (rawText?: string, forceCloud = false) => {
    const typed = (rawText ?? input).trim();
    if (!typed || loading) return;

    const currentAttached = rawText ? null : attachedOpp;
    const outgoingText = currentAttached
      ? `Regarding "${currentAttached.title}" at ${currentAttached.company} (${currentAttached.category || "Opportunity"}, ${currentAttached.match_score}/100 match): ${typed}`
      : typed;
    const displayText = currentAttached
      ? `[${currentAttached.company} · ${currentAttached.title}]\n${typed}`
      : typed;

    setInput("");
    setAttachedOpp(null);
    setShowAttachMenu(false);
    setShowOppPicker(false);
    setShowQuickHelp(false);
    setMessages((prev) => [...prev, { role: "user", content: displayText }]);
    setThinkingStep(forceCloud ? 1 : 0);
    setLoading(true);
    try {
      const res = await sendAgentChat(outgoingText, forceCloud);
      if (res.conversation_id) setConversationId(res.conversation_id);
      setMessages((prev) => [
        ...prev,
        {
          id: res.message_id ?? undefined,
          message_id: res.message_id ?? null,
          role: "assistant",
          content: res.reply,
          actions_taken: res.actions_taken || [],
          ui_commands: res.ui_commands || [],
          opportunities_referenced: res.opportunities_referenced || [],
          suggested_actions: res.suggested_actions || [],
          confirmation_required: res.confirmation_required ?? null,
          handled_by: res.handled_by,
          route_tier: res.route_tier,
        },
      ]);
      if (res.ui_commands && res.ui_commands.length > 0) {
        onUiCommands(res.ui_commands);
      }
      fetchAgentStats()
        .then((st) => setAgentStats(st))
        .catch(() => {});
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Could not reach agent";
      toast.error(msg);
      setMessages((prev) => [
        ...prev,
        { role: "assistant", content: "Sorry — I ran into a temporary issue. Please try again in a moment." },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handleReset = async () => {
    try {
      await resetAgentChat();
      setMessages([]);
      setConversationId(null);
      toast.success("Started a fresh conversation");
    } catch {
      toast.error("Could not reset chat");
    }
  };

  const handleConfirm = async (
    msgIndex: number,
    req: AgentConfirmationRequest,
    approved: boolean
  ) => {
    if (confirmingIdx !== null) return;
    setConfirmingIdx(msgIndex);
    try {
      const res = await confirmAgentAction({
        conversation_id: conversationId,
        action: req.action,
        params: req.params || {},
        approved,
      });
      setMessages((prev) => {
        const next = prev.map((item, i) =>
          i === msgIndex
            ? { ...item, confirmation_resolved: (approved ? "confirmed" : "cancelled") as "confirmed" | "cancelled" }
            : item
        );
        next.push({
          role: "assistant",
          content: res.reply,
          actions_taken: res.actions_taken || [],
          ui_commands: res.ui_commands || [],
          opportunities_referenced: res.opportunities_referenced || [],
        });
        return next;
      });
      if (res.ui_commands && res.ui_commands.length > 0) {
        onUiCommands(res.ui_commands);
      }
      fetchAgentStats()
        .then((st) => setAgentStats(st))
        .catch(() => {});
      if (approved) {
        toast.success("Action completed");
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Could not process confirmation";
      toast.error(msg);
    } finally {
      setConfirmingIdx(null);
    }
  };

  const handlePdfChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      toast.error("Only PDF resumes are supported");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      toast.error("PDF must be 5 MB or smaller");
      return;
    }
    setUploadingPdf(true);
    setMessages((prev) => [...prev, { role: "user", content: `Uploading resume PDF: ${file.name}` }]);
    try {
      const res = await uploadAgentResume(file, conversationId);
      if (res.conversation_id) setConversationId(res.conversation_id);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          actions_taken: res.actions_taken || [],
          ui_commands: res.ui_commands || [],
        },
      ]);
      toast.success("Resume PDF parsed & saved");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "PDF upload failed";
      toast.error(msg);
      setMessages((prev) => [
        ...prev,
        { role: "assistant", content: `Could not parse ${file.name}: ${msg}` },
      ]);
    } finally {
      setUploadingPdf(false);
    }
  };

  const handleFeedback = async (msgIndex: number, feedback: 1 | -1) => {
    const target = messages[msgIndex];
    const msgId = target?.message_id || target?.id;
    if (!target || target.user_feedback) return;

    setMessages((prev) =>
      prev.map((m, i) => (i === msgIndex ? { ...m, user_feedback: feedback } : m))
    );
    if (!msgId) return;
    try {
      await sendAgentFeedback(msgId, feedback);
      if (feedback === 1) {
        toast.success("Saved feedback — helps the local agent learn!");
      }
    } catch {
      toast.error("Could not save feedback");
    }
  };

  const handleAskCloudInstead = (assistantIndex: number) => {
    // Find the preceding user message
    for (let i = assistantIndex - 1; i >= 0; i--) {
      if (messages[i].role === "user" && messages[i].content.trim()) {
        handleSend(messages[i].content, true);
        return;
      }
    }
  };

  const handleOppChipClick = (opp: AgentOppRef) => {
    onUiCommands([
      {
        type: "highlight_opportunity",
        id: opp.id,
        tab: opp.status || "INBOX",
      },
    ]);
  };

  return (
    <aside
      aria-label="Career Co-Pilot Chat"
      aria-hidden={!isOpen}
      style={{
        transition: "transform 420ms cubic-bezier(0.22, 1, 0.36, 1), opacity 320ms cubic-bezier(0.22, 1, 0.36, 1)",
      }}
      className={`fixed top-0 right-0 z-40 h-dvh w-full md:w-[380px] lg:w-[400px] bg-white dark:bg-slate-900 border-l border-slate-200 dark:border-slate-800 shadow-2xl flex flex-col will-change-[transform,opacity] ${isOpen ? "translate-x-0 opacity-100 pointer-events-auto" : "translate-x-full opacity-0 pointer-events-none"
        }`}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 px-4 py-3.5 border-b border-slate-200 dark:border-slate-800 shrink-0">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="w-8 h-8 rounded-xl bg-indigo-600 text-white flex items-center justify-center shrink-0">
            <Bot className="w-4 h-4" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100 truncate">Career Co-Pilot</h2>
              {agentStats && agentStats.total_turns > 0 && (
                <span
                  className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800/70 shrink-0"
                  title={`Est. ~${agentStats.est_tokens_saved.toLocaleString()} tokens saved across ${agentStats.total_turns} turns`}
                >
                  {Math.round(agentStats.local_hit_rate_pct)}% local
                </span>
              )}
            </div>
            <p className="text-[11px] text-slate-500 dark:text-slate-400 truncate">Ask, triage &amp; manage sources</p>
          </div>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={handleReset}
            className="p-2 rounded-lg text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            title="New conversation"
          >
            <RotateCcw className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={onClose}
            className="p-2 rounded-lg text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            aria-label="Close Agent Drawer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Messages */}
      <div className="flex-1 overflow-y-auto px-4 py-4 space-y-3.5 agent-scroll">
        {loadingHistory ? (
          <div className="flex items-center justify-center py-10 text-xs text-slate-400 gap-2">
            <Loader2 className="w-4 h-4 animate-spin" />
            Loading conversation...
          </div>
        ) : messages.length === 0 ? (
          <div className="space-y-4 pt-6">
            <div className="text-center space-y-1.5">
              <div className="w-11 h-11 rounded-2xl bg-indigo-50 dark:bg-indigo-950/60 text-indigo-600 dark:text-indigo-400 flex items-center justify-center mx-auto">
                <Sparkles className="w-5 h-5" />
              </div>
              <p className="text-sm font-bold text-slate-900 dark:text-slate-100">How can I help today?</p>
              <p className="text-xs text-slate-500 dark:text-slate-400 max-w-xs mx-auto">
                Paste any Telegram/ATS link, mute dealbreakers, check stats, or ask which job to apply to first.
              </p>
            </div>
            <div className="flex flex-wrap justify-center gap-1.5">
              {STARTER_CHIPS.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  onClick={() => handleSend(chip)}
                  className="px-3 py-1.5 rounded-full text-xs font-medium bg-slate-100 hover:bg-indigo-50 dark:bg-slate-800 dark:hover:bg-indigo-950/50 text-slate-700 dark:text-slate-200 hover:text-indigo-700 dark:hover:text-indigo-300 border border-slate-200 dark:border-slate-700 transition-colors"
                >
                  {chip}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((m, idx) => (
            <div
              key={m.id || idx}
              className={`flex flex-col ${m.role === "user" ? "items-end" : "items-start"}`}
            >
              <div
                className={`max-w-[88%] rounded-2xl px-3.5 py-2.5 text-xs sm:text-sm ${m.role === "user"
                  ? "bg-indigo-600 text-white rounded-br-md"
                  : "bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-100 rounded-bl-md border border-slate-200/70 dark:border-slate-700/60"
                  }`}
              >
                <FormattedMessage content={m.content} isUser={m.role === "user"} />
              </div>

              {/* Inline Action Badges, Route Label & Thumbs Feedback */}
              {m.role === "assistant" && (
                <div className="flex flex-wrap items-center gap-1 mt-1.5 max-w-[92%]">
                  {(m.route_tier || m.handled_by) && (
                    <span
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium border ${
                        m.route_tier === "tier05_distilled" || m.handled_by === "tier05_distilled"
                          ? "bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800/70"
                          : m.route_tier === "tier07_local_ml" || m.handled_by === "tier07_local_ml"
                            ? "bg-sky-50 dark:bg-sky-950/30 text-sky-700 dark:text-sky-300 border-sky-200 dark:border-sky-800/70"
                            : m.route_tier === "tier0_local" || m.handled_by === "tier0"
                              ? "bg-amber-50 dark:bg-amber-950/30 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800/70"
                              : "bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400 border-slate-200 dark:border-slate-700"
                      }`}
                    >
                      {m.route_tier === "tier05_distilled" || m.handled_by === "tier05_distilled"
                        ? "Learned · 0 AI calls"
                        : m.route_tier === "tier07_local_ml" || m.handled_by === "tier07_local_ml"
                          ? "Local ML · 0 AI calls"
                          : m.route_tier === "tier0_cache" || m.handled_by === "tier0_cache"
                            ? "Cached · 0 AI calls"
                            : m.route_tier === "tier0_local" || m.handled_by === "tier0"
                              ? "Local · 0 AI calls"
                              : m.handled_by === "sql_fallback"
                                ? "SQL fallback"
                                : "Cloud AI"}
                    </span>
                  )}
                  {(m.actions_taken || []).map((act, aIdx) => (
                    <span
                      key={aIdx}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800"
                    >
                      <CheckCircle2 className="w-2.5 h-2.5" />
                      {act}
                    </span>
                  ))}
                  {!m.confirmation_required && (
                    <span className="inline-flex items-center gap-0.5 ml-1">
                      <button
                        type="button"
                        disabled={Boolean(m.user_feedback)}
                        onClick={() => handleFeedback(idx, 1)}
                        className={`p-1 rounded-md transition-colors ${
                          m.user_feedback === 1
                            ? "text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/40"
                            : "text-slate-400 hover:text-emerald-600 dark:hover:text-emerald-400 disabled:opacity-40"
                        }`}
                        title="Helpful"
                        aria-label="Helpful"
                      >
                        <ThumbsUp className="w-3 h-3" />
                      </button>
                      <button
                        type="button"
                        disabled={Boolean(m.user_feedback)}
                        onClick={() => handleFeedback(idx, -1)}
                        className={`p-1 rounded-md transition-colors ${
                          m.user_feedback === -1
                            ? "text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/40"
                            : "text-slate-400 hover:text-rose-600 dark:hover:text-rose-400 disabled:opacity-40"
                        }`}
                        title="Not helpful"
                        aria-label="Not helpful"
                      >
                        <ThumbsDown className="w-3 h-3" />
                      </button>
                    </span>
                  )}
                  {m.user_feedback === -1 &&
                    (m.route_tier === "tier0_local" ||
                      m.route_tier === "tier05_distilled" ||
                      m.route_tier === "tier07_local_ml" ||
                      m.handled_by === "tier0" ||
                      m.handled_by === "tier05_distilled" ||
                      m.handled_by === "tier07_local_ml") && (
                      <button
                        type="button"
                        disabled={loading}
                        onClick={() => handleAskCloudInstead(idx)}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 disabled:opacity-50 transition-colors"
                      >
                        Ask Cloud AI instead
                      </button>
                    )}
                </div>
              )}

              {/* Clickable Opportunity Chips */}
              {m.role === "assistant" && m.opportunities_referenced && m.opportunities_referenced.length > 0 && (
                <div className="flex flex-wrap gap-1.5 mt-1.5 max-w-[88%]">
                  {m.opportunities_referenced.map((opp) => (
                    <button
                      key={opp.id}
                      type="button"
                      onClick={() => handleOppChipClick(opp)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-white dark:bg-slate-900 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 transition-colors"
                    >
                      <span className="truncate max-w-[180px]">{opp.company} · {opp.match_score}</span>
                      <ArrowUpRight className="w-3 h-3 shrink-0" />
                    </button>
                  ))}
                </div>
              )}

              {/* Suggested Quick-Action Follow-Up Pills */}
              {m.role === "assistant" && m.suggested_actions && m.suggested_actions.length > 0 && (
                <div className="flex flex-wrap gap-1.5 mt-1.5 max-w-[92%]">
                  {m.suggested_actions.map((act, saIdx) => (
                    <button
                      key={`${act.label}-${saIdx}`}
                      type="button"
                      disabled={loading}
                      onClick={() => handleSend(act.message)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 disabled:opacity-50 transition-colors"
                    >
                      {act.label}
                    </button>
                  ))}
                </div>
              )}

              {/* Inline Confirmation Card for Destructive / Bulk Actions */}
              {m.role === "assistant" && m.confirmation_required && (
                <div className="mt-2 max-w-[92%] rounded-xl border border-amber-300/80 dark:border-amber-700/70 bg-amber-50/90 dark:bg-amber-950/30 p-3 space-y-2">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
                    <div className="min-w-0">
                      <p className="text-xs font-bold text-amber-900 dark:text-amber-200">
                        {m.confirmation_required.title || "Confirm action?"}
                      </p>
                      {m.confirmation_required.description && (
                        <p className="text-[11px] text-amber-800/90 dark:text-amber-300/80 mt-0.5">
                          {m.confirmation_required.description}
                        </p>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={Boolean(m.confirmation_resolved) || confirmingIdx === idx}
                      onClick={() => handleConfirm(idx, m.confirmation_required!, true)}
                      className="px-3 py-1.5 rounded-lg text-[11px] font-bold bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-50 transition-colors"
                    >
                      {confirmingIdx === idx ? "Running..." : m.confirmation_resolved === "confirmed" ? "Confirmed" : "Confirm"}
                    </button>
                    <button
                      type="button"
                      disabled={Boolean(m.confirmation_resolved) || confirmingIdx === idx}
                      onClick={() => handleConfirm(idx, m.confirmation_required!, false)}
                      className="px-3 py-1.5 rounded-lg text-[11px] font-semibold bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-300 dark:border-slate-600 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 transition-colors"
                    >
                      {m.confirmation_resolved === "cancelled" ? "Cancelled" : "Cancel"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          ))
        )}

        {loading && (
          <div className="flex items-start">
            <div className="max-w-[88%] rounded-2xl rounded-bl-md bg-slate-100 dark:bg-slate-800 border border-slate-200/70 dark:border-slate-700/60 px-3.5 py-2.5 space-y-1.5">
              <div className="inline-flex items-center gap-2 text-xs font-medium text-slate-700 dark:text-slate-200">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-500 shrink-0" />
                <span>{THINKING_STEPS[thinkingStep]}</span>
              </div>
              <div className="flex items-center gap-1">
                {THINKING_STEPS.map((_, sIdx) => (
                  <span
                    key={sIdx}
                    className={`h-1 rounded-full transition-all duration-300 ${sIdx <= thinkingStep ? "w-5 bg-indigo-500" : "w-2 bg-slate-300 dark:bg-slate-600"
                      }`}
                  />
                ))}
              </div>
            </div>
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      {/* Persistent Collapsible "What I can do for you" Quick Actions */}
      {messages.length > 0 && (
        <div className="border-t border-slate-200/80 dark:border-slate-800/80 bg-slate-50/70 dark:bg-slate-900/70 shrink-0">
          <button
            type="button"
            onClick={() => setShowQuickHelp((v) => !v)}
            className="w-full flex items-center justify-between gap-2 px-3.5 py-2 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:text-indigo-600 dark:hover:text-indigo-400 transition-colors"
          >
            <span className="inline-flex items-center gap-1.5">
              <Sparkles className="w-3.5 h-3.5 text-indigo-500" />
              What I can do for you
            </span>
            {showQuickHelp ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronUp className="w-3.5 h-3.5" />}
          </button>
          {showQuickHelp && (
            <div className="px-3 pb-2.5 max-h-48 overflow-y-auto agent-scroll space-y-2">
              {QUICK_ACTION_GROUPS.map((group) => (
                <div key={group.label}>
                  <p className="text-[10px] font-bold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1">
                    {group.label}
                  </p>
                  <div className="flex flex-wrap gap-1">
                    {group.items.map((item) => (
                      <button
                        key={item}
                        type="button"
                        disabled={loading}
                        onClick={() => handleSend(item)}
                        className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-white dark:bg-slate-800 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 text-slate-700 dark:text-slate-200 hover:text-indigo-700 dark:hover:text-indigo-300 border border-slate-200 dark:border-slate-700 disabled:opacity-50 transition-colors"
                      >
                        {item}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Input */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          handleSend();
        }}
        className="relative p-3 border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shrink-0"
      >
        <input
          ref={fileInputRef}
          type="file"
          accept=".pdf,application/pdf"
          onChange={handlePdfChange}
          className="hidden"
        />

        {/* + Action Menu Popover */}
        {showAttachMenu && (
          <div className="absolute bottom-[calc(100%+8px)] left-3 z-30 w-56 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl p-1.5 space-y-1">
            <button
              type="button"
              onClick={() => {
                setShowAttachMenu(false);
                fileInputRef.current?.click();
              }}
              className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 hover:text-indigo-700 dark:hover:text-indigo-300 transition-colors text-left"
            >
              <FileUp className="w-4 h-4 text-indigo-500 shrink-0" />
              <div>
                <p>Upload Resume (PDF)</p>
                <p className="text-[10px] font-normal text-slate-400">Max 5 MB</p>
              </div>
            </button>
            <button
              type="button"
              onClick={() => {
                setShowAttachMenu(false);
                setShowOppPicker(true);
              }}
              className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 hover:text-indigo-700 dark:hover:text-indigo-300 transition-colors text-left"
            >
              <Layers className="w-4 h-4 text-cyan-500 shrink-0" />
              <div>
                <p>Select Opportunity / Card</p>
                <p className="text-[10px] font-normal text-slate-400">Ask directly about a job or exam</p>
              </div>
            </button>
          </div>
        )}

        {/* Searchable Opportunity Card Picker */}
        {showOppPicker && (
          <div className="absolute bottom-[calc(100%+8px)] left-3 right-3 z-30 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-2xl overflow-hidden">
            <div className="flex items-center gap-2 px-3 py-2 border-b border-slate-200 dark:border-slate-800">
              <Search className="w-3.5 h-3.5 text-slate-400 shrink-0" />
              <input
                type="text"
                value={oppSearch}
                onChange={(e) => setOppSearch(e.target.value)}
                placeholder="Search job, company, or exam..."
                className="flex-1 min-w-0 bg-transparent text-xs text-slate-900 dark:text-slate-100 placeholder-slate-400 focus:outline-none"
                autoFocus
              />
              <button
                type="button"
                onClick={() => setShowOppPicker(false)}
                className="p-1 rounded-md text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
                aria-label="Close card picker"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
            <div className="max-h-56 overflow-y-auto agent-scroll p-1.5 space-y-1">
              {opportunities
                .filter((o) => {
                  const q = oppSearch.trim().toLowerCase();
                  if (!q) return o.status !== "DISMISSED";
                  return (
                    (o.title || "").toLowerCase().includes(q) ||
                    (o.company || "").toLowerCase().includes(q) ||
                    (o.category || "").toLowerCase().includes(q)
                  );
                })
                .slice(0, 20)
                .map((opp) => (
                  <button
                    key={opp.id}
                    type="button"
                    onClick={() => {
                      setAttachedOpp(opp);
                      setShowOppPicker(false);
                      setOppSearch("");
                      onUiCommands([
                        {
                          type: "highlight_opportunity",
                          id: opp.id,
                          tab: opp.status || "INBOX",
                        },
                      ]);
                    }}
                    className="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-xl text-left hover:bg-indigo-50 dark:hover:bg-indigo-950/50 transition-colors"
                  >
                    <div className="min-w-0">
                      <p className="text-xs font-semibold text-slate-800 dark:text-slate-100 truncate">
                        {opp.title}
                      </p>
                      <p className="text-[10px] text-slate-500 dark:text-slate-400 truncate">
                        {opp.company} · {opp.category || "Opportunity"}
                      </p>
                    </div>
                    <span className="text-[10px] font-bold px-1.5 py-0.5 rounded-md bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 shrink-0">
                      {opp.match_score}
                    </span>
                  </button>
                ))}
              {opportunities.length === 0 && (
                <p className="text-center text-xs text-slate-400 py-6">No opportunities loaded yet.</p>
              )}
            </div>
          </div>
        )}

        {/* Attached Opportunity Context Chip */}
        {attachedOpp && (
          <div className="flex items-center justify-between gap-2 mb-2 px-2.5 py-1.5 rounded-xl bg-indigo-50 dark:bg-indigo-950/50 border border-indigo-200 dark:border-indigo-800/80 text-xs">
            <div className="flex items-center gap-1.5 min-w-0">
              <Layers className="w-3.5 h-3.5 text-indigo-500 shrink-0" />
              <span className="font-semibold text-indigo-700 dark:text-indigo-300 truncate">
                {attachedOpp.company} · {attachedOpp.title}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setAttachedOpp(null)}
              className="p-0.5 rounded-md text-indigo-500 hover:bg-indigo-100 dark:hover:bg-indigo-900/60 shrink-0"
              aria-label="Remove attached opportunity"
            >
              <X className="w-3 h-3" />
            </button>
          </div>
        )}

        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={uploadingPdf || loading}
            onClick={() => {
              setShowOppPicker(false);
              setShowAttachMenu((v) => !v);
            }}
            className={`p-2.5 rounded-xl transition-all disabled:opacity-50 shrink-0 ${
              showAttachMenu
                ? "bg-indigo-600 text-white"
                : "bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
            }`}
            title="Add resume PDF or select an opportunity card"
            aria-label="Open attachment menu"
          >
            {uploadingPdf ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Plus className={`w-4 h-4 transition-transform duration-200 ${showAttachMenu ? "rotate-45" : ""}`} />
            )}
          </button>
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              attachedOpp
                ? `Ask about ${attachedOpp.company}...`
                : "Ask anything or tap + to attach..."
            }
            className="flex-1 min-w-0 bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-xl px-3 py-2.5 text-xs sm:text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500"
          />
          <button
            type="submit"
            disabled={loading || uploadingPdf || !input.trim()}
            className="p-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50 transition-colors shrink-0"
            aria-label="Send message"
          >
            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
          </button>
        </div>
      </form>
    </aside>
  );
}
