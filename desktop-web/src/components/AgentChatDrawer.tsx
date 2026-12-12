"use client";

import { useEffect, useRef, useState } from "react";
import {
  AgentMessage,
  AgentOppRef,
  AgentUiCommand,
  fetchAgentHistory,
  resetAgentChat,
  sendAgentChat,
} from "@/lib/api";
import { Bot, X, Send, Loader2, RotateCcw, CheckCircle2, Sparkles, ArrowUpRight } from "lucide-react";
import { toast } from "sonner";

interface Props {
  isOpen: boolean;
  onClose: () => void;
  onUiCommands: (cmds: AgentUiCommand[]) => void;
}

const STARTER_CHIPS = [
  "Which job should I apply to first?",
  "Show my sources",
  "Mute bond",
  "Inbox stats",
];

export default function AgentChatDrawer({ isOpen, onClose, onUiCommands }: Props) {
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    fetchAgentHistory()
      .then((data) => {
        if (!cancelled) setMessages(data.messages || []);
      })
      .catch(() => {
        // silent fallback for fresh chat
      })
      .finally(() => {
        if (!cancelled) setLoadingHistory(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  if (!isOpen) return null;

  const handleSend = async (rawText?: string) => {
    const text = (rawText ?? input).trim();
    if (!text || loading) return;

    setInput("");
    setMessages((prev) => [...prev, { role: "user", content: text }]);
    setLoading(true);
    try {
      const res = await sendAgentChat(text);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          actions_taken: res.actions_taken || [],
          ui_commands: res.ui_commands || [],
          opportunities_referenced: res.opportunities_referenced || [],
        },
      ]);
      if (res.ui_commands && res.ui_commands.length > 0) {
        onUiCommands(res.ui_commands);
      }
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
      toast.success("Started a fresh conversation");
    } catch {
      toast.error("Could not reset chat");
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
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-xs">
      <div className="w-full max-w-md h-full bg-white dark:bg-slate-900 border-l border-slate-200 dark:border-slate-800 shadow-2xl flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between gap-2 px-4 py-3.5 border-b border-slate-200 dark:border-slate-800 shrink-0">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-8 h-8 rounded-xl bg-indigo-600 text-white flex items-center justify-center shrink-0">
              <Bot className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100 truncate">Career Co-Pilot</h2>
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
        <div className="flex-1 overflow-y-auto px-4 py-4 space-y-3.5">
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
                  className={`max-w-[88%] rounded-2xl px-3.5 py-2.5 text-xs sm:text-sm leading-relaxed whitespace-pre-wrap ${
                    m.role === "user"
                      ? "bg-indigo-600 text-white rounded-br-md"
                      : "bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-100 rounded-bl-md border border-slate-200/70 dark:border-slate-700/60"
                  }`}
                >
                  {m.content}
                </div>

                {/* Inline Action Badges */}
                {m.role === "assistant" && m.actions_taken && m.actions_taken.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-1.5 max-w-[88%]">
                    {m.actions_taken.map((act, aIdx) => (
                      <span
                        key={aIdx}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800"
                      >
                        <CheckCircle2 className="w-2.5 h-2.5" />
                        {act}
                      </span>
                    ))}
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
              </div>
            ))
          )}

          {loading && (
            <div className="flex items-start">
              <div className="inline-flex items-center gap-2 px-3.5 py-2.5 rounded-2xl rounded-bl-md bg-slate-100 dark:bg-slate-800 text-xs text-slate-500 dark:text-slate-400">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-500" />
                Thinking...
              </div>
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        {/* Input */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
          className="p-3 border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shrink-0"
        >
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask anything or paste a source link..."
              className="flex-1 min-w-0 bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-xl px-3 py-2.5 text-xs sm:text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
            <button
              type="submit"
              disabled={loading || !input.trim()}
              className="p-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50 transition-colors shrink-0"
              aria-label="Send message"
            >
              {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
