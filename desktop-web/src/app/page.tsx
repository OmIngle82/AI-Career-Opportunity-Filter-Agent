"use client";

import { useCallback, useEffect, useState } from "react";
import { AgentUiCommand, cleanupInbox, fetchOfficialExamTracker, fetchOpportunities, fetchOpportunitiesInsights, OfficialExamTrackerItem, OpportunitiesInsights, Opportunity, PipelineStage, apiFetch } from "@/lib/api";
import OpportunityCard from "@/components/OpportunityCard";
import AddSourceModal from "@/components/AddSourceModal";
import AddJobModal from "@/components/AddJobModal";
import AgentChatDrawer from "@/components/AgentChatDrawer";
import { ThemeToggle } from "@/components/ThemeToggle";
import { 
  Loader2, 
  RefreshCw, 
  Plus, 
  Settings, 
  Bot, 
  LogOut, 
  Inbox, 
  Bookmark, 
  CheckCircle2, 
  Archive, 
  Layers,
  Timer,
  Search,
  X,
  Sparkles,
  ArrowUpDown,
  BarChart3,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  ShieldCheck
} from "lucide-react";
import Link from "next/link";
import Image from "next/image";
import { createClient, SupabaseClient } from "@supabase/supabase-js";
import { toast } from "sonner";
import { useAuth } from "@/lib/AuthContext";

let realtimeClient: SupabaseClient | null = null;
function getRealtimeClient(): SupabaseClient | null {
  if (realtimeClient) return realtimeClient;
  const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL || "";
  const supabaseKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || "";
  if (!supabaseUrl || !supabaseKey) return null;
  realtimeClient = createClient(supabaseUrl, supabaseKey);
  return realtimeClient;
}

type StatusTab = 'INBOX' | 'SAVED' | 'APPLIED' | 'DISMISSED' | 'ALL';

export default function Dashboard() {
  const [opportunities, setOpportunities] = useState<Opportunity[]>([]);
  const [activeStatusTab, setActiveStatusTab] = useState<StatusTab>('INBOX');
  const [appliedStageFilter, setAppliedStageFilter] = useState<'ALL' | PipelineStage>('ALL');
  const [activeFilter, setActiveFilter] = useState('All');
  const [closingSoonOnly, setClosingSoonOnly] = useState(false);
  const [includeLowMatches, setIncludeLowMatches] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [sortBy, setSortBy] = useState<'match' | 'newest' | 'closing_soon'>('match');
  const [isCleaningInbox, setIsCleaningInbox] = useState(false);
  const [loading, setLoading] = useState(true);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [isAddJobOpen, setIsAddJobOpen] = useState(false);
  const [isAgentOpen, setIsAgentOpen] = useState(false);
  const [highlightedOppId, setHighlightedOppId] = useState<string | null>(null);
  const [insights, setInsights] = useState<OpportunitiesInsights | null>(null);
  const [showInsights, setShowInsights] = useState(false);
  const [examTracker, setExamTracker] = useState<OfficialExamTrackerItem[]>([]);
  const [isSyncing, setIsSyncing] = useState(false);
  const [isCrawling, setIsCrawling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { username, logout } = useAuth();

  const handleStatusChange = (id: string, newStatus: 'INBOX' | 'SAVED' | 'APPLIED' | 'DISMISSED') => {
    setOpportunities((prev) =>
      prev.map((opp) =>
        opp.id === id
          ? {
              ...opp,
              status: newStatus,
              pipeline_stage: newStatus === 'APPLIED' ? (opp.pipeline_stage || 'APPLIED') : opp.pipeline_stage,
            }
          : opp
      )
    );
  };

  const handleCrmUpdate = (id: string, updated: Partial<Opportunity>) => {
    setOpportunities((prev) =>
      prev.map((opp) => (opp.id === id ? { ...opp, ...updated } : opp))
    );
  };

  const handleAgentUiCommands = (cmds: AgentUiCommand[]) => {
    for (const cmd of cmds) {
      if (cmd.type === "switch_tab" && cmd.tab) {
        setActiveStatusTab(cmd.tab);
      } else if (cmd.type === "refresh_feed") {
        loadData(includeLowMatches);
      } else if (cmd.type === "highlight_opportunity" && cmd.id) {
        const targetId = cmd.id;
        if (cmd.tab) {
          setActiveStatusTab(cmd.tab);
        }
        setHighlightedOppId(targetId);
        setTimeout(() => {
          document.getElementById(`opp-card-${targetId}`)?.scrollIntoView({
            behavior: "smooth",
            block: "center",
          });
        }, 120);
        setTimeout(() => {
          setHighlightedOppId((prev) => (prev === targetId ? null : prev));
        }, 3120);
      }
    }
  };

  const handleCleanInbox = async () => {
    setIsCleaningInbox(true);
    try {
      const res = await cleanupInbox();
      if (res.cleaned_count > 0) {
        toast.success(`Archived ${res.cleaned_count} expired or low-match leads`);
        await loadData(includeLowMatches);
      } else {
        toast.info("Inbox is already clean!");
      }
    } catch {
      toast.error("Failed to clean inbox");
    } finally {
      setIsCleaningInbox(false);
    }
  };

  const handleSync = async () => {
    setIsSyncing(true);
    toast.promise(
      apiFetch(`/sync-sources`, { method: "POST" }).then(() => {
        setTimeout(() => {
          loadData(includeLowMatches);
          setIsSyncing(false);
        }, 3000);
      }),
      {
        loading: 'Sync started in the background...',
        success: 'Sync complete! Refreshing...',
        error: 'Sync failed'
      }
    );
  };

  const handleDeepCrawl = async () => {
    setIsCrawling(true);
    toast.info('Agentic Deep Crawl initiated. This may take a few minutes...');
    try {
      await apiFetch(`/search/run-agentic-search`, { method: "POST" });
      toast.success('Deep Crawl complete!');
      loadData(includeLowMatches);
    } catch (e) {
      console.error(e);
      toast.error('Deep Crawl failed to connect to backend.');
    } finally {
      setIsCrawling(false);
    }
  };

  const loadData = useCallback(async (lowMatches: boolean) => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchOpportunities(lowMatches);
      setOpportunities(data);
      fetchOpportunitiesInsights().then(setInsights).catch(() => {});
      fetchOfficialExamTracker().then(setExamTracker).catch(() => {});
    } catch (err: unknown) {
      console.error("Failed to load opportunities:", err);
      setError("Failed to connect to the backend server. Please ensure the FastAPI backend is running.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData(includeLowMatches);
  }, [includeLowMatches, loadData]);

  useEffect(() => {
    // Setup Supabase Realtime
    const supabase = getRealtimeClient();
    if (!supabase) return;

    const channel = supabase.channel('custom-insert-channel')
      .on('postgres_changes', { event: 'INSERT', schema: 'public', table: 'opportunities' }, (payload: { new: Opportunity }) => {
        setOpportunities((prev) => [payload.new, ...prev]);
        toast.success("New opportunity discovered!");
      })
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  return (
    <div
      className={`min-h-screen p-3 sm:p-4 md:p-8 ${
        isAgentOpen ? "md:mr-[380px] lg:mr-[400px]" : ""
      }`}
    >
      <div className="max-w-7xl mx-auto">
        <header className="flex items-center justify-between gap-3 mb-4 md:mb-10 sticky top-0 bg-slate-50/90 dark:bg-slate-950/90 backdrop-blur-xl z-20 py-3 md:py-4 border-b border-slate-200 dark:border-slate-800 -mx-3 px-3 sm:-mx-4 sm:px-4 md:mx-0 md:px-0">
          <div className="flex items-center gap-2.5 sm:gap-3 min-w-0">
            <Image
              src="/logo.svg"
              alt="AI Career Filter Logo"
              width={40}
              height={40}
              className="w-8 h-8 sm:w-9 sm:h-9 md:w-10 md:h-10 rounded-xl shadow-xs shrink-0"
              priority
            />
            <div className="min-w-0">
              <h1 className="text-xl sm:text-2xl md:text-4xl font-extrabold bg-gradient-to-r from-indigo-500 to-cyan-500 bg-clip-text text-transparent truncate">
                AI Career Filter
              </h1>
              <p className="hidden sm:block text-slate-500 dark:text-slate-400 mt-0.5 md:mt-1 text-xs md:text-base">
                Your personalized, AI-scored opportunities dashboard.
              </p>
            </div>
          </div>
          
          {/* Mobile Compact Header Controls */}
          <div className="flex md:hidden items-center gap-1.5 shrink-0">
            <ThemeToggle />
            <Link 
              href="/profile"
              className="p-2 bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 rounded-xl border border-slate-200 dark:border-slate-700 shadow-sm"
              aria-label="Preferences"
              title="Preferences"
            >
              <Settings className="w-4 h-4" />
            </Link>
            <button
              onClick={logout}
              className="p-2 bg-white dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:text-red-500 rounded-xl border border-slate-200 dark:border-slate-700 shadow-sm"
              aria-label="Logout"
              title={`Logout (${username || 'User'})`}
            >
              <LogOut className="w-4 h-4" />
            </button>
          </div>

          {/* Desktop Full Header Controls */}
          <div className="hidden md:flex flex-wrap items-center gap-3">
            <ThemeToggle />

            <Link 
              href="/profile"
              className="flex items-center justify-center gap-2 px-4 py-2 bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 rounded-xl transition-all border border-slate-200 dark:border-slate-700 shadow-sm"
            >
              <Settings className="w-4 h-4" />
              <span>Preferences</span>
            </Link>
            <button 
              onClick={() => setIsAddJobOpen(true)}
              className="flex items-center justify-center gap-2 px-4 py-2 bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700 text-indigo-600 dark:text-indigo-400 font-medium rounded-xl transition-all border border-indigo-200 dark:border-indigo-800/60 shadow-sm"
            >
              <Plus className="w-4 h-4" />
              <span>Add Job</span>
            </button>
            <button 
              onClick={() => setIsModalOpen(true)}
              className="flex items-center justify-center gap-2 px-4 py-2 bg-white dark:bg-slate-800 hover:bg-slate-50 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 rounded-xl transition-all border border-slate-200 dark:border-slate-700 shadow-sm"
            >
              <Plus className="w-4 h-4" />
              <span>Add Source</span>
            </button>
            <button 
              onClick={handleSync}
              disabled={isSyncing}
              className="flex items-center justify-center gap-2 px-4 py-2 bg-emerald-600 hover:bg-emerald-500 text-white rounded-xl transition-all shadow-sm shadow-emerald-500/20 disabled:opacity-50"
            >
              {isSyncing ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
              <span>Sync</span>
            </button>
            <button 
              onClick={handleDeepCrawl}
              disabled={isCrawling}
              className="flex items-center justify-center gap-2 px-4 py-2 bg-indigo-600 hover:bg-indigo-500 text-white rounded-xl transition-all shadow-sm shadow-indigo-500/20 disabled:opacity-50"
            >
              {isCrawling ? <Loader2 className="w-4 h-4 animate-spin" /> : <Bot className="w-4 h-4" />}
              <span>Deep Crawl</span>
            </button>
            <div className="flex items-center gap-2 border-l border-slate-200 dark:border-slate-700 pl-3 ml-1">
              <span className="text-sm font-medium text-slate-700 dark:text-slate-300">
                {username}
              </span>
              <button
                onClick={logout}
                className="p-2 text-slate-500 hover:text-red-500 hover:bg-red-50 dark:hover:bg-red-900/20 rounded-lg transition-colors"
                title="Logout"
              >
                <LogOut className="w-4 h-4" />
              </button>
            </div>
          </div>
        </header>

        {/* Mobile Non-Sticky Action Bar */}
        <div className="grid grid-cols-2 gap-2 mb-5 md:hidden">
          <button 
            onClick={() => setIsAddJobOpen(true)}
            className="flex items-center justify-center gap-1.5 px-2.5 py-2.5 bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800 text-indigo-600 dark:text-indigo-400 rounded-xl transition-all border border-indigo-200 dark:border-indigo-800/60 shadow-sm text-xs font-semibold"
          >
            <Plus className="w-3.5 h-3.5 shrink-0" />
            <span className="truncate">Add Job</span>
          </button>
          <button 
            onClick={() => setIsModalOpen(true)}
            className="flex items-center justify-center gap-1.5 px-2.5 py-2.5 bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 rounded-xl transition-all border border-slate-200 dark:border-slate-800 shadow-sm text-xs font-semibold"
          >
            <Plus className="w-3.5 h-3.5 shrink-0" />
            <span className="truncate">Add Source</span>
          </button>
          <button 
            onClick={handleSync}
            disabled={isSyncing}
            className="flex items-center justify-center gap-1.5 px-2.5 py-2.5 bg-emerald-600 hover:bg-emerald-500 text-white rounded-xl transition-all shadow-sm shadow-emerald-500/20 disabled:opacity-50 text-xs font-semibold"
          >
            {isSyncing ? <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" /> : <RefreshCw className="w-3.5 h-3.5 shrink-0" />}
            <span>Sync</span>
          </button>
          <button 
            onClick={handleDeepCrawl}
            disabled={isCrawling}
            className="flex items-center justify-center gap-1.5 px-2.5 py-2.5 bg-indigo-600 hover:bg-indigo-500 text-white rounded-xl transition-all shadow-sm shadow-indigo-500/20 disabled:opacity-50 text-xs font-semibold"
          >
            {isCrawling ? <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" /> : <Bot className="w-3.5 h-3.5 shrink-0" />}
            <span className="truncate">Deep Crawl</span>
          </button>
        </div>

        <AddJobModal
          isOpen={isAddJobOpen}
          onClose={() => setIsAddJobOpen(false)}
          onCaptured={(newOpp) => {
            setOpportunities((prev) => [newOpp, ...prev]);
            setActiveStatusTab('INBOX');
          }}
        />

        <AddSourceModal 
          isOpen={isModalOpen} 
          onClose={() => setIsModalOpen(false)} 
          onSuccess={() => {}} 
        />

        {/* ATS Status Navigation Tabs */}
        {(() => {
          const statusTabs: { id: StatusTab; label: string; icon: React.ComponentType<{ className?: string }>; count: number; badgeColor: string }[] = [
            {
              id: 'INBOX',
              label: 'Inbox',
              icon: Inbox,
              count: opportunities.filter(o => !o.status || o.status === 'INBOX').length,
              badgeColor: 'bg-indigo-100 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-800'
            },
            {
              id: 'SAVED',
              label: 'Saved',
              icon: Bookmark,
              count: opportunities.filter(o => o.status === 'SAVED').length,
              badgeColor: 'bg-amber-100 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800'
            },
            {
              id: 'APPLIED',
              label: 'Applied',
              icon: CheckCircle2,
              count: opportunities.filter(o => o.status === 'APPLIED').length,
              badgeColor: 'bg-emerald-100 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800'
            },
            {
              id: 'DISMISSED',
              label: 'Archived',
              icon: Archive,
              count: opportunities.filter(o => o.status === 'DISMISSED').length,
              badgeColor: 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-700'
            },
            {
              id: 'ALL',
              label: 'All Leads',
              icon: Layers,
              count: opportunities.length,
              badgeColor: 'bg-cyan-100 dark:bg-cyan-950/60 text-cyan-700 dark:text-cyan-300 border-cyan-200 dark:border-cyan-800'
            }
          ];

          const appliedOpps = opportunities.filter((o) => o.status === 'APPLIED');
          const stageFilters: { id: 'ALL' | PipelineStage; label: string; count: number }[] = [
            { id: 'ALL', label: 'All', count: appliedOpps.length },
            { id: 'APPLIED', label: 'Applied', count: appliedOpps.filter((o) => (o.pipeline_stage || 'APPLIED') === 'APPLIED').length },
            { id: 'OA', label: 'OA', count: appliedOpps.filter((o) => o.pipeline_stage === 'OA').length },
            { id: 'INTERVIEW', label: 'Interview', count: appliedOpps.filter((o) => o.pipeline_stage === 'INTERVIEW').length },
            { id: 'OFFER', label: 'Offer', count: appliedOpps.filter((o) => o.pipeline_stage === 'OFFER').length },
            { id: 'REJECTED', label: 'Rejected', count: appliedOpps.filter((o) => o.pipeline_stage === 'REJECTED').length },
          ];

          const q = searchQuery.trim().toLowerCase();
          const filteredOpportunities = opportunities
            .filter((opp) => {
              const oppStatus = opp.status || 'INBOX';
              if (activeStatusTab !== 'ALL' && oppStatus !== activeStatusTab) {
                return false;
              }
              if (activeStatusTab === 'APPLIED' && appliedStageFilter !== 'ALL') {
                if ((opp.pipeline_stage || 'APPLIED') !== appliedStageFilter) {
                  return false;
                }
              }
              if (activeFilter !== 'All' && (opp.category || 'Other') !== activeFilter) {
                return false;
              }
              if (closingSoonOnly && !opp.application_deadline) {
                return false;
              }
              if (q) {
                const title = (opp.title || '').toLowerCase();
                const company = (opp.company || '').toLowerCase();
                const tagsStr = (opp.tags || []).join(' ').toLowerCase();
                if (!title.includes(q) && !company.includes(q) && !tagsStr.includes(q)) {
                  return false;
                }
              }
              return true;
            })
            .sort((a, b) => {
              if (sortBy === 'closing_soon' || closingSoonOnly) {
                const da = a.application_deadline ? new Date(a.application_deadline).getTime() : a.exam_date ? new Date(a.exam_date).getTime() : Number.MAX_SAFE_INTEGER;
                const db = b.application_deadline ? new Date(b.application_deadline).getTime() : b.exam_date ? new Date(b.exam_date).getTime() : Number.MAX_SAFE_INTEGER;
                return da - db;
              }
              if (sortBy === 'newest') {
                const ta = a.created_at ? new Date(a.created_at).getTime() : 0;
                const tb = b.created_at ? new Date(b.created_at).getTime() : 0;
                return tb - ta;
              }
              return (b.match_score || 0) - (a.match_score || 0);
            });

          return (
            <>
              {/* ATS Primary Status Tabs */}
              <div className="flex items-center gap-1.5 sm:gap-2 mb-3 sm:mb-4 overflow-x-auto pb-2 scrollbar-hide border-b border-slate-200 dark:border-slate-800 -mx-3 px-3 sm:mx-0 sm:px-0">
                {statusTabs.map((tab) => {
                  const Icon = tab.icon;
                  const isActive = activeStatusTab === tab.id;
                  return (
                    <button
                      key={tab.id}
                      onClick={() => setActiveStatusTab(tab.id)}
                      className={`flex items-center gap-1.5 sm:gap-2 px-3 sm:px-3.5 py-1.5 sm:py-2 rounded-xl text-xs sm:text-sm font-semibold transition-all whitespace-nowrap shrink-0 ${
                        isActive
                          ? "bg-slate-900 text-white dark:bg-white dark:text-slate-900 shadow-sm"
                          : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800/60"
                      }`}
                    >
                      <Icon className="w-3.5 h-3.5 sm:w-4 sm:h-4" />
                      <span>{tab.label}</span>
                      <span
                        className={`text-[11px] sm:text-xs px-1.5 sm:px-2 py-0.5 rounded-full font-bold border ${
                          isActive
                            ? "bg-white/20 dark:bg-slate-900/20 text-current border-transparent"
                            : tab.badgeColor
                        }`}
                      >
                        {tab.count}
                      </span>
                    </button>
                  );
                })}
              </div>

              {/* Category Filter Pills & Student Controls */}
              {activeStatusTab === 'APPLIED' && (
                <div className="flex flex-wrap items-center gap-1.5 mb-3">
                  {stageFilters.map((st) => {
                    const active = appliedStageFilter === st.id;
                    return (
                      <button
                        key={st.id}
                        type="button"
                        onClick={() => setAppliedStageFilter(st.id)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold transition-all border ${
                          active
                            ? "bg-emerald-600 text-white border-emerald-600 shadow-xs"
                            : "bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800"
                        }`}
                      >
                        <span>{st.label}</span>
                        <span className={`text-[10px] px-1.5 py-0.2 rounded-full ${active ? "bg-white/20 text-white" : "bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400"}`}>
                          {st.count}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}

              <div className="flex items-center gap-1.5 sm:gap-2 mb-3 overflow-x-auto pb-2 scrollbar-hide -mx-3 px-3 sm:mx-0 sm:px-0">
                {['All', 'Job', 'Internship', 'Exam', 'Hackathon', 'Other'].map((f) => (
                  <button
                    key={f}
                    onClick={() => setActiveFilter(f)}
                    className={`px-3 sm:px-3.5 py-1 rounded-full text-xs font-medium transition-all whitespace-nowrap shrink-0 border ${
                      activeFilter === f
                        ? "bg-indigo-50 dark:bg-indigo-500/10 text-indigo-700 dark:text-indigo-400 border-indigo-200 dark:border-indigo-500/20 shadow-sm"
                        : "bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800"
                    }`}
                  >
                    {f === 'All' ? 'All Types' : f + 's'}
                  </button>
                ))}
                <button
                  onClick={() => setClosingSoonOnly((v) => !v)}
                  className={`inline-flex items-center gap-1 px-3 sm:px-3.5 py-1 rounded-full text-xs font-semibold transition-all whitespace-nowrap shrink-0 border ${
                    closingSoonOnly
                      ? "bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 border-amber-300 dark:border-amber-700 shadow-sm"
                      : "bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800"
                  }`}
                >
                  <Timer className="w-3 h-3" />
                  <span>Closing Soon</span>
                </button>
                <button
                  onClick={() => setIncludeLowMatches((v) => !v)}
                  className={`px-3 sm:px-3.5 py-1 rounded-full text-xs font-medium transition-all whitespace-nowrap shrink-0 border ${
                    includeLowMatches
                      ? "bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900 border-transparent"
                      : "bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400 border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800"
                  }`}
                >
                  {includeLowMatches ? "Showing <60 Matches" : "Include <60 Matches"}
                </button>
              </div>

              {/* Search, Sort & 1-Tap Inbox Hygiene Toolbar */}
              <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 mb-6 sm:mb-8">
                <div className="relative flex-1 min-w-0">
                  <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search role, company, or #tag..."
                    className="w-full pl-9 pr-8 py-2 text-xs sm:text-sm bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl text-slate-900 dark:text-slate-100 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      onClick={() => setSearchQuery('')}
                      className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
                      aria-label="Clear search"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-2 sm:flex items-center gap-2 shrink-0">
                  <div className="relative flex items-center">
                    <ArrowUpDown className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 pointer-events-none" />
                    <select
                      value={sortBy}
                      onChange={(e) => setSortBy(e.target.value as 'match' | 'newest' | 'closing_soon')}
                      aria-label="Sort opportunities"
                      className="w-full sm:w-auto pl-8 pr-3 py-2 text-xs font-semibold bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl text-slate-700 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                    >
                      <option value="match">Highest Match</option>
                      <option value="newest">Newest</option>
                      <option value="closing_soon">Closing Soonest</option>
                    </select>
                  </div>
                  <button
                    type="button"
                    onClick={handleCleanInbox}
                    disabled={isCleaningInbox}
                    className="inline-flex items-center justify-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-xl bg-white dark:bg-slate-900 hover:bg-rose-50 dark:hover:bg-rose-950/30 text-slate-700 dark:text-slate-200 hover:text-rose-700 dark:hover:text-rose-300 border border-slate-200 dark:border-slate-800 transition-colors disabled:opacity-50"
                    title="Archive expired or low-match (<60) leads in Inbox"
                  >
                    {isCleaningInbox ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5 text-amber-500" />}
                    <span>Clean Inbox</span>
                  </button>
                </div>
              </div>

              {/* Collapsible Funnel & Weekly Skill-Gap Insights Bar */}
              {insights && (
                <div className="mb-5 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200/80 dark:border-slate-800 shadow-xs overflow-hidden">
                  <button
                    type="button"
                    onClick={() => setShowInsights((v) => !v)}
                    className="w-full flex items-center justify-between gap-2 px-4 py-2.5 text-left hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors"
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      <BarChart3 className="w-4 h-4 text-indigo-500 shrink-0" />
                      <span className="text-xs sm:text-sm font-bold text-slate-800 dark:text-slate-100 truncate">
                        Pipeline &amp; Skill-Gap Insights
                      </span>
                      <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 shrink-0">
                        {insights.funnel.total_applied} Applied
                      </span>
                    </div>
                    {showInsights ? (
                      <ChevronUp className="w-4 h-4 text-slate-400 shrink-0" />
                    ) : (
                      <ChevronDown className="w-4 h-4 text-slate-400 shrink-0" />
                    )}
                  </button>
                  {showInsights && (
                    <div className="px-4 pb-3.5 pt-1 border-t border-slate-100 dark:border-slate-800 space-y-3">
                      <div className="flex flex-wrap gap-1.5 text-xs">
                        <span className="px-2.5 py-1 rounded-lg bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 font-semibold">
                          Applied: {insights.funnel.applied}
                        </span>
                        <span className="px-2.5 py-1 rounded-lg bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-800 font-semibold">
                          OA: {insights.funnel.oa}
                        </span>
                        <span className="px-2.5 py-1 rounded-lg bg-indigo-50 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 font-semibold">
                          Interview: {insights.funnel.interview}
                        </span>
                        <span className="px-2.5 py-1 rounded-lg bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 font-semibold">
                          Offer: {insights.funnel.offer}
                        </span>
                        <span className="px-2.5 py-1 rounded-lg bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800 font-semibold">
                          Rejected: {insights.funnel.rejected}
                        </span>
                      </div>
                      {insights.top_missing_skills.length > 0 && (
                        <div>
                          <p className="text-[11px] font-semibold text-slate-500 dark:text-slate-400 mb-1.5">
                            Top Skills to Brush Up (Last 30d High-Match Leads):
                          </p>
                          <div className="flex flex-wrap gap-1.5">
                            {insights.top_missing_skills.map((item) => (
                              <span
                                key={item.keyword}
                                className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-800"
                              >
                                <span>{item.keyword}</span>
                                <span className="text-[10px] opacity-75">×{item.count}</span>
                              </span>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}

              {/* Verified Official Exam Tracker Strip (shown when Exams filter is selected) */}
              {activeFilter === 'Exam' && examTracker.length > 0 && (
                <div className="mb-5 p-3.5 sm:p-4 rounded-2xl bg-gradient-to-br from-indigo-50/80 to-cyan-50/60 dark:from-indigo-950/30 dark:to-cyan-950/20 border border-indigo-200/80 dark:border-indigo-800/60">
                  <div className="flex items-center justify-between gap-2 mb-3">
                    <div className="flex items-center gap-1.5 text-xs sm:text-sm font-bold text-indigo-900 dark:text-indigo-200">
                      <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
                      <span>Verified Official Exam Tracker</span>
                    </div>
                    <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-white/80 dark:bg-slate-900/70 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700">
                      Curated Portals
                    </span>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
                    {examTracker.map((ex) => {
                      const st = ex.status_label;
                      const badgeCls =
                        st === 'OPEN'
                          ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800"
                          : st === 'OPENING_SOON'
                            ? "bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 border-amber-200 dark:border-amber-800"
                            : st === 'UPCOMING'
                              ? "bg-cyan-100 text-cyan-800 dark:bg-cyan-950/60 dark:text-cyan-300 border-cyan-200 dark:border-cyan-800"
                              : "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400 border-slate-200 dark:border-slate-700";
                      return (
                        <div
                          key={ex.family}
                          className="flex flex-col justify-between gap-2 p-3 rounded-xl bg-white dark:bg-slate-900/90 border border-slate-200/80 dark:border-slate-800"
                        >
                          <div className="space-y-1">
                            <div className="flex items-start justify-between gap-2">
                              <p className="text-xs font-bold text-slate-900 dark:text-slate-100 leading-snug">
                                {ex.title}
                              </p>
                              <span className={`px-1.5 py-0.5 rounded-md text-[9px] font-bold uppercase border shrink-0 ${badgeCls}`}>
                                {st.replace('_', ' ')}
                              </span>
                            </div>
                            <p className="text-[11px] text-slate-500 dark:text-slate-400">
                              {ex.organization}
                            </p>
                            {(ex.registration_start || ex.application_deadline || ex.exam_date) && (
                              <p className="text-[10px] font-medium text-indigo-700 dark:text-indigo-300">
                                {ex.registration_start ? `Opens ${ex.registration_start}` : ""}
                                {ex.application_deadline ? ` · Closes ${ex.application_deadline}` : ""}
                                {ex.exam_date ? ` · Exam ${ex.exam_date}` : ""}
                              </p>
                            )}
                            {ex.stipend_or_ctc && (
                              <p className="text-[10px] font-semibold text-emerald-700 dark:text-emerald-400">
                                {ex.stipend_or_ctc}
                              </p>
                            )}
                          </div>
                          <a
                            href={ex.official_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center justify-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 transition-colors"
                          >
                            <span>Official Portal</span>
                            <ExternalLink className="w-3 h-3" />
                          </a>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {loading ? (
                <div className="flex flex-col items-center justify-center py-20 text-slate-500 dark:text-slate-400">
                  <Loader2 className="w-10 h-10 animate-spin text-indigo-500 mb-4" />
                  <p>Fetching latest evaluated opportunities...</p>
                </div>
              ) : error ? (
                <div className="flex flex-col items-center justify-center py-20 text-rose-600 dark:text-rose-400 border border-dashed border-rose-200 dark:border-rose-900/50 rounded-3xl bg-rose-50 dark:bg-rose-950/20">
                  <p className="text-lg font-semibold">Error Loading Feed</p>
                  <p className="text-sm mt-2">{error}</p>
                </div>
              ) : filteredOpportunities.length === 0 ? (
                <div className="flex flex-col items-center justify-center py-20 text-slate-500 dark:text-slate-400 border border-dashed border-slate-200 dark:border-slate-800 rounded-3xl bg-white dark:bg-slate-900/30 px-6">
                  {activeStatusTab === 'INBOX' && (
                    <>
                      <Inbox className="w-10 h-10 text-slate-400 mb-3" />
                      <p className="text-lg font-semibold text-slate-700 dark:text-slate-300">Your Inbox is Clear</p>
                      <p className="text-sm mt-1 text-center max-w-sm text-slate-500 dark:text-slate-400">
                        All new leads have been reviewed or triaged. Check your <b>Saved</b> or <b>Applied</b> tabs, or trigger a <b>Sync</b> or <b>Deep Crawl</b>.
                      </p>
                    </>
                  )}
                  {activeStatusTab === 'SAVED' && (
                    <>
                      <Bookmark className="w-10 h-10 text-amber-500 mb-3" />
                      <p className="text-lg font-semibold text-slate-700 dark:text-slate-300">No Saved Opportunities</p>
                      <p className="text-sm mt-1 text-center max-w-sm text-slate-500 dark:text-slate-400">
                        Star any opportunity in your Inbox by clicking the bookmark icon to review and apply to it later.
                      </p>
                    </>
                  )}
                  {activeStatusTab === 'APPLIED' && (
                    <>
                      <CheckCircle2 className="w-10 h-10 text-emerald-500 mb-3" />
                      <p className="text-lg font-semibold text-slate-700 dark:text-slate-300">No Applications Tracked Yet</p>
                      <p className="text-sm mt-1 text-center max-w-sm text-slate-500 dark:text-slate-400">
                        When you apply for a job or internship, click <b>Mark Applied</b> on its card to track it here.
                      </p>
                    </>
                  )}
                  {activeStatusTab === 'DISMISSED' && (
                    <>
                      <Archive className="w-10 h-10 text-slate-400 mb-3" />
                      <p className="text-lg font-semibold text-slate-700 dark:text-slate-300">No Archived Opportunities</p>
                      <p className="text-sm mt-1 text-center max-w-sm text-slate-500 dark:text-slate-400">
                        Dismissed opportunities will be kept here and automatically purged after 30 days.
                      </p>
                    </>
                  )}
                  {activeStatusTab === 'ALL' && (
                    <>
                      <p className="text-lg font-semibold text-slate-700 dark:text-slate-300">No opportunities found</p>
                      <p className="text-sm mt-2 text-center max-w-sm text-slate-500 dark:text-slate-400">
                        Try changing your category filter, or trigger a Sync or Deep Crawl to fetch new data.
                      </p>
                    </>
                  )}
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3 sm:gap-4 lg:gap-6">
                  {filteredOpportunities.map((opp) => (
                    <OpportunityCard 
                      key={opp.id} 
                      opportunity={opp} 
                      onStatusChange={handleStatusChange} 
                      onCrmUpdate={handleCrmUpdate}
                      isHighlighted={highlightedOppId === opp.id}
                    />
                  ))}
                </div>
              )}
            </>
          );
        })()}
      </div>

      {/* Floating AI Agent Icon Button (Lower Right, all screens) */}
      {!isAgentOpen && (
        <button
          type="button"
          onClick={() => setIsAgentOpen(true)}
          className="fixed bottom-5 right-5 z-30 w-13 h-13 rounded-full bg-gradient-to-br from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white shadow-lg shadow-indigo-600/35 flex items-center justify-center active:scale-95 hover:scale-105 transition-all"
          aria-label="Talk to AI Agent"
          title="Talk to AI Agent"
        >
          <Sparkles className="w-6 h-6" />
        </button>
      )}

      <AgentChatDrawer
        isOpen={isAgentOpen}
        onClose={() => setIsAgentOpen(false)}
        onUiCommands={handleAgentUiCommands}
        opportunities={opportunities}
      />
    </div>
  );
}
