"use client";

import React, { useState, useEffect, useRef } from "react";
import Link from "next/link";
import { UploadCloud, Bot, Loader2, Sparkles, Check, Send, ArrowLeft, LogOut, GraduationCap, Briefcase, Bell, FileText, Save, X, Plus, ShieldBan, Moon, Trash2, ShieldCheck, CheckCircle2, AlertTriangle, XCircle, RefreshCw, Copy, ChevronDown, ChevronUp } from "lucide-react";
import { apiFetch, ResumeAtsAudit, ResumeTrack, runResumeAtsAudit, sendTestTelegramAlert } from "@/lib/api";
import { useAuth } from "@/lib/AuthContext";
import { ThemeToggle } from "@/components/ThemeToggle";
import { toast } from "sonner";

export default function ProfilePage() {
  const [preferences, setPreferences] = useState({
    roles: "",
    tech_stack: "",
    locations: "",
    work_modes: "",
    min_salary: "",
    active_commitments: "",
    target_exams: ""
  });
  const [graduationBatch, setGraduationBatch] = useState("2027");
  const [degreeBranch, setDegreeBranch] = useState("B.E. IT/CS");
  const [experienceLevel, setExperienceLevel] = useState("Student / Fresher (0-1 yr)");
  const [targetExamTracks, setTargetExamTracks] = useState<string[]>(["GATE", "TCS NQT", "ISRO / DRDO / BARC"]);
  const [telegramChatId, setTelegramChatId] = useState("");
  const [minAlertScore, setMinAlertScore] = useState(60);
  const [dailyDigestEnabled, setDailyDigestEnabled] = useState(true);
  const [mutedKeywords, setMutedKeywords] = useState<string[]>(["bond", "unpaid", "night shift", "service agreement"]);
  const [mutedInput, setMutedInput] = useState("");
  const [resumeTracks, setResumeTracks] = useState<ResumeTrack[]>([]);
  const [quietHoursEnabled, setQuietHoursEnabled] = useState(false);
  const [quietHoursStart, setQuietHoursStart] = useState("23:00");
  const [quietHoursEnd, setQuietHoursEnd] = useState("07:00");
  const [rawResumeText, setRawResumeText] = useState("");
  const [showResumeText, setShowResumeText] = useState(false);
  const [atsAudit, setAtsAudit] = useState<ResumeAtsAudit | null>(null);
  const [atsTab, setAtsTab] = useState<"overview" | "pros_cons" | "improvements">("overview");
  const [isAuditing, setIsAuditing] = useState(false);
  
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);

  // Modal & AI State
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [isSynthesizing, setIsSynthesizing] = useState(false);
  const [isRefining, setIsRefining] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [isTestingTelegram, setIsTestingTelegram] = useState(false);
  const { username, logout } = useAuth();
  
  const [synthesis, setSynthesis] = useState<{ summary: string[], directive: string }>({ summary: [], directive: "" });
  const [feedback, setFeedback] = useState("");

  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadProfile = async () => {
    try {
      const res = await apiFetch(`/profile`);
      if (res.ok) {
        const data = await res.json();
        setPreferences(data.form_preferences || {
          roles: "", tech_stack: "", locations: "", work_modes: "", min_salary: "", active_commitments: "", target_exams: ""
        });
        setGraduationBatch(data.graduation_batch || "2027");
        setDegreeBranch(data.degree_branch || "B.E. IT/CS");
        setExperienceLevel(data.experience_level || "Student / Fresher (0-1 yr)");
        setTargetExamTracks(Array.isArray(data.target_exam_tracks) && data.target_exam_tracks.length > 0 ? data.target_exam_tracks : ["GATE", "TCS NQT"]);
        setTelegramChatId(data.telegram_chat_id || "");
        setMinAlertScore(typeof data.min_alert_score === "number" ? data.min_alert_score : 60);
        setDailyDigestEnabled(typeof data.daily_digest_enabled === "boolean" ? data.daily_digest_enabled : true);
        if (Array.isArray(data.muted_keywords)) {
          setMutedKeywords(data.muted_keywords);
        }
        if (Array.isArray(data.resume_tracks)) {
          setResumeTracks(data.resume_tracks);
        }
        setQuietHoursEnabled(Boolean(data.quiet_hours_enabled));
        setQuietHoursStart(data.quiet_hours_start || "23:00");
        setQuietHoursEnd(data.quiet_hours_end || "07:00");
        setRawResumeText(data.raw_resume_text || "");
        if (data.resume_ats_audit) {
          setAtsAudit(data.resume_ats_audit);
        }
        if (data.ai_filter_directive) {
          setSynthesis({ summary: data.summary, directive: data.ai_filter_directive });
        }
      }
    } catch (err) {
      console.error(err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadProfile();
  }, []);

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files || e.target.files.length === 0) return;
    const file = e.target.files[0];
    
    setUploading(true);
    const formData = new FormData();
    formData.append("file", file);

    try {
      const res = await apiFetch(`/profile/upload-resume`, {
        method: "POST",
        body: formData
      });
      if (res.ok) {
        const data = await res.json();
        setRawResumeText(data.extracted_text);
        toast.success("Resume successfully extracted!");
      } else {
        const err = await res.json();
        toast.error(`Upload failed: ${err.detail || "Unknown error"}`);
      }
    } catch (err) {
      console.error(err);
      toast.error("Error uploading file.");
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleGenerateDirective = async () => {
    setIsModalOpen(true);
    setIsSynthesizing(true);
    
    try {
      const res = await apiFetch(`/profile/synthesize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          preferences: {
            ...preferences,
            graduation_batch: graduationBatch,
            degree_branch: degreeBranch,
            experience_level: experienceLevel,
            target_exam_tracks: targetExamTracks,
          },
          resume_text: rawResumeText
        })
      });
      if (res.ok) {
        const data = await res.json();
        setSynthesis(data);
      } else {
        toast.error("Error synthesizing profile.");
        setIsModalOpen(false);
      }
    } catch (err) {
      console.error(err);
      toast.error("Network error.");
      setIsModalOpen(false);
    } finally {
      setIsSynthesizing(false);
    }
  };

  const handleRefine = async () => {
    if (!feedback.trim()) return;
    setIsRefining(true);
    
    try {
      const res = await apiFetch(`/profile/refine`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_summary: synthesis.summary,
          current_directive: synthesis.directive,
          feedback: feedback
        })
      });
      if (res.ok) {
        const data = await res.json();
        setSynthesis(data);
        setFeedback("");
      } else {
        toast.error("Error refining directive.");
      }
    } catch (err) {
      console.error(err);
      toast.error("Network error.");
    } finally {
      setIsRefining(false);
    }
  };

  const handleConfirmAndActivate = async () => {
    setIsSaving(true);
    try {
      const res = await apiFetch(`/profile/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          form_preferences: preferences,
          raw_resume_text: rawResumeText,
          ai_filter_directive: synthesis.directive,
          graduation_batch: graduationBatch,
          degree_branch: degreeBranch,
          experience_level: experienceLevel,
          target_exam_tracks: targetExamTracks,
          telegram_chat_id: telegramChatId,
          min_alert_score: minAlertScore,
          daily_digest_enabled: dailyDigestEnabled,
          muted_keywords: mutedKeywords,
          resume_tracks: resumeTracks,
          quiet_hours_enabled: quietHoursEnabled,
          quiet_hours_start: quietHoursStart,
          quiet_hours_end: quietHoursEnd,
        })
      });
      if (res.ok) {
        toast.success("AI Persona Compiled & Activated!");
        setIsModalOpen(false);
      } else {
        toast.error("Error saving profile.");
      }
    } catch (err) {
      console.error(err);
      toast.error("Network error.");
    } finally {
      setIsSaving(false);
    }
  };

  const handleQuickSave = async () => {
    setIsSaving(true);
    try {
      const res = await apiFetch(`/profile/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          form_preferences: preferences,
          raw_resume_text: rawResumeText,
          ai_filter_directive: synthesis.directive,
          graduation_batch: graduationBatch,
          degree_branch: degreeBranch,
          experience_level: experienceLevel,
          target_exam_tracks: targetExamTracks,
          telegram_chat_id: telegramChatId,
          min_alert_score: minAlertScore,
          daily_digest_enabled: dailyDigestEnabled,
          muted_keywords: mutedKeywords,
          resume_tracks: resumeTracks,
          quiet_hours_enabled: quietHoursEnabled,
          quiet_hours_start: quietHoursStart,
          quiet_hours_end: quietHoursEnd,
        })
      });
      if (res.ok) {
        toast.success("Preferences saved!");
      } else {
        toast.error("Error saving preferences.");
      }
    } catch (err) {
      console.error(err);
      toast.error("Network error.");
    } finally {
      setIsSaving(false);
    }
  };

  const handleTestTelegram = async () => {
    setIsTestingTelegram(true);
    try {
      const res = await sendTestTelegramAlert(telegramChatId);
      toast.success(res.message || "Test Telegram alert sent!");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Could not send test Telegram alert";
      toast.error(msg);
    } finally {
      setIsTestingTelegram(false);
    }
  };

  const handleRunAtsAudit = async (forceRefresh = false) => {
    if (!rawResumeText.trim()) {
      toast.error("Upload your PDF resume first.");
      return;
    }
    setIsAuditing(true);
    try {
      const res = await runResumeAtsAudit(rawResumeText, forceRefresh);
      setAtsAudit(res.audit);
      toast.success(res.cached ? "Loaded cached ATS Resume Audit" : `ATS Audit complete: ${res.audit.ats_score}/100`);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Could not audit resume";
      toast.error(msg);
    } finally {
      setIsAuditing(false);
    }
  };

  if (loading) return <div className="min-h-screen flex items-center justify-center text-slate-500 dark:text-slate-400"><Loader2 className="animate-spin w-8 h-8" /></div>;

  return (
    <div className="min-h-screen">
      <nav className="border-b border-slate-200 dark:border-slate-800 bg-white/80 dark:bg-slate-950/80 backdrop-blur-xl sticky top-0 z-40">
        <div className="max-w-6xl mx-auto px-4 md:px-6 h-14 sm:h-16 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <Link 
              href="/" 
              className="p-2 -ml-2 rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors shrink-0"
              aria-label="Back to Dashboard"
            >
              <ArrowLeft className="w-5 h-5" />
            </Link>
            <span className="font-bold text-slate-900 dark:text-slate-100 tracking-tight truncate">Preferences &amp; AI Persona</span>
          </div>
          <div className="flex items-center gap-2 sm:gap-3 shrink-0">
            <ThemeToggle />
            <div className="flex items-center gap-2 border-l border-slate-200 dark:border-slate-700 pl-2 sm:pl-3">
              <span className="hidden sm:inline text-sm font-medium text-slate-700 dark:text-slate-300">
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
        </div>
      </nav>

      <main className="max-w-6xl mx-auto px-4 md:px-6 py-6 sm:py-8 pb-28 md:pb-10">
        {/* Compact Header + Desktop Primary Actions */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 mb-6">
          <div>
            <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-slate-900 dark:text-white">
              Student Profile &amp; Filter Rules
            </h1>
            <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-1">
              Fine-tune your batch, exam radar, Telegram alerts, and AI scoring directive.
            </p>
          </div>
          <div className="hidden md:flex items-center gap-2.5 shrink-0">
            <button
              type="button"
              onClick={handleQuickSave}
              disabled={isSaving}
              className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl text-sm font-semibold bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 shadow-xs disabled:opacity-50"
            >
              {isSaving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
              Save Changes
            </button>
            <button
              type="button"
              onClick={handleGenerateDirective}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-sm font-bold bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm shadow-indigo-600/20"
            >
              <Sparkles className="w-4 h-4" />
              Compile AI Directive
            </button>
          </div>
        </div>

        {/* 2-Column Bento Grid */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
          {/* Left Column (7 cols on desktop): Eligibility, Exam Tracks & Career Constraints */}
          <div className="lg:col-span-7 space-y-5">
            {/* Student Eligibility & Exam Radar */}
            <section className="bg-white dark:bg-slate-900 border border-slate-200/80 dark:border-slate-800 rounded-2xl shadow-xs p-4 sm:p-5">
              <div className="flex items-center gap-2 mb-1">
                <GraduationCap className="w-4 h-4 text-indigo-500 shrink-0" />
                <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-slate-100">Student Eligibility &amp; Exam Radar</h2>
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400 mb-4">Automatically rejects wrong graduation batches and 2+ yr senior roles.</p>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-4">
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Graduation Batch</label>
                  <select value={graduationBatch} onChange={(e) => setGraduationBatch(e.target.value)} className="w-full bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100">
                    {["2025", "2026", "2027", "2028", "2029"].map((yr) => (
                      <option key={yr} value={yr}>{yr} Batch</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Degree &amp; Branch</label>
                  <input type="text" value={degreeBranch} onChange={(e) => setDegreeBranch(e.target.value)} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100" placeholder="e.g. B.E. IT/CS" />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Experience Level</label>
                  <select value={experienceLevel} onChange={(e) => setExperienceLevel(e.target.value)} className="w-full bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100">
                    <option value="Student / Fresher (0-1 yr)">Student / Fresher (0-1 yr)</option>
                    <option value="Internship Only">Internship Only</option>
                    <option value="0-2 Years">0-2 Years</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-2">Target Exam &amp; Drive Tracks</label>
                <div className="flex flex-wrap gap-1.5">
                  {["GATE", "TCS NQT", "ISRO / DRDO / BARC", "NIC / NIELIT", "Infosys HackWithInfy", "Off-Campus Hackathons"].map((track) => {
                    const selected = targetExamTracks.includes(track);
                    return (
                      <button
                        type="button"
                        key={track}
                        onClick={() =>
                          setTargetExamTracks((prev) =>
                            prev.includes(track) ? prev.filter((t) => t !== track) : [...prev, track]
                          )
                        }
                        className={`px-3 py-1 rounded-full text-xs font-semibold border ${
                          selected
                            ? "bg-indigo-600 text-white border-indigo-600 shadow-2xs"
                            : "bg-slate-50 dark:bg-slate-800 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-700"
                        }`}
                      >
                        {track}
                      </button>
                    );
                  })}
                </div>
              </div>
            </section>

            {/* Consolidated Role, Location & Compensation Card */}
            <section className="bg-white dark:bg-slate-900 border border-slate-200/80 dark:border-slate-800 rounded-2xl shadow-xs p-4 sm:p-5">
              <div className="flex items-center gap-2 mb-4">
                <Briefcase className="w-4 h-4 text-cyan-500 shrink-0" />
                <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-slate-100">Roles, Stack &amp; Constraints</h2>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Target Titles</label>
                  <input type="text" value={preferences.roles || ""} onChange={(e) => setPreferences({ ...preferences, roles: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. SDE, Data Analyst, AI Intern" />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Tech Stack / Skills</label>
                  <input type="text" value={preferences.tech_stack || ""} onChange={(e) => setPreferences({ ...preferences, tech_stack: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. React, Python, SQL" />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Preferred Cities</label>
                  <input type="text" value={preferences.locations || ""} onChange={(e) => setPreferences({ ...preferences, locations: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. Pune, Mumbai, Remote" />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Work Modes</label>
                  <input type="text" value={preferences.work_modes || ""} onChange={(e) => setPreferences({ ...preferences, work_modes: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. Remote, Hybrid, On-site" />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Min Salary / Stipend</label>
                  <input type="text" value={preferences.min_salary || ""} onChange={(e) => setPreferences({ ...preferences, min_salary: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. 25k INR/month" />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Active Commitments</label>
                  <input type="text" value={preferences.active_commitments || ""} onChange={(e) => setPreferences({ ...preferences, active_commitments: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. Full-time Student" />
                </div>
                <div className="sm:col-span-2">
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Additional Exam Notes</label>
                  <input type="text" value={preferences.target_exams || ""} onChange={(e) => setPreferences({ ...preferences, target_exams: e.target.value })} className="w-full bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400" placeholder="e.g. GATE 2027 CS, TCS NQT, PSU IT Officer" />
                </div>
                <div className="sm:col-span-2 pt-2 border-t border-slate-100 dark:border-slate-800">
                  <div className="flex items-center justify-between gap-2 mb-1.5">
                    <label className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-600 dark:text-slate-400">
                      <ShieldBan className="w-3.5 h-3.5 text-rose-500" />
                      Dealbreaker / Muted Keywords (Pre-LLM Skip)
                    </label>
                    <span className="text-[11px] text-slate-400">Skipped before AI scoring</span>
                  </div>
                  <div className="flex gap-2 mb-2">
                    <input
                      type="text"
                      value={mutedInput}
                      onChange={(e) => setMutedInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          const val = mutedInput.trim().toLowerCase();
                          if (val && !mutedKeywords.includes(val)) {
                            setMutedKeywords((prev) => [...prev, val]);
                          }
                          setMutedInput("");
                        }
                      }}
                      className="flex-1 bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100 placeholder-slate-400"
                      placeholder="Add dealbreaker (e.g. bond, unpaid, night shift)"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const val = mutedInput.trim().toLowerCase();
                        if (val && !mutedKeywords.includes(val)) {
                          setMutedKeywords((prev) => [...prev, val]);
                        }
                        setMutedInput("");
                      }}
                      className="inline-flex items-center gap-1 px-3 py-2 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 shrink-0"
                    >
                      <Plus className="w-3.5 h-3.5" />
                      Add
                    </button>
                  </div>
                  {mutedKeywords.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {mutedKeywords.map((kw) => (
                        <span
                          key={kw}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800"
                        >
                          {kw}
                          <button
                            type="button"
                            onClick={() => setMutedKeywords((prev) => prev.filter((item) => item !== kw))}
                            className="hover:text-rose-900 dark:hover:text-rose-100"
                            aria-label={`Remove ${kw}`}
                          >
                            <X className="w-3 h-3" />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            </section>
          </div>

          {/* Right Column (5 cols on desktop): Telegram Alerts, Resume & Active Directive */}
          <div className="lg:col-span-5 space-y-5">
            {/* Telegram & Alert Controls */}
            <section className="bg-white dark:bg-slate-900 border border-slate-200/80 dark:border-slate-800 rounded-2xl shadow-xs p-4 sm:p-5">
              <div className="flex items-center justify-between gap-2 mb-4">
                <div className="flex items-center gap-2">
                  <Bell className="w-4 h-4 text-emerald-500 shrink-0" />
                  <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-slate-100">Telegram Alerts</h2>
                </div>
                <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800">
                  @NewCareerAlerts_bot
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mb-3.5">
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Telegram Chat ID</label>
                  <div className="flex gap-1.5">
                    <input type="text" value={telegramChatId} onChange={(e) => setTelegramChatId(e.target.value)} className="flex-1 min-w-0 bg-transparent border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100" placeholder="e.g. 1220500210" />
                    <button
                      type="button"
                      onClick={handleTestTelegram}
                      disabled={isTestingTelegram || !telegramChatId.trim()}
                      className="inline-flex items-center gap-1 px-2.5 py-2 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-50 shrink-0"
                      title="Send Test Telegram Alert"
                    >
                      {isTestingTelegram ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                      <span className="hidden sm:inline">Test</span>
                    </button>
                  </div>
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-600 dark:text-slate-400 mb-1.5">Min Alert Score</label>
                  <select value={minAlertScore} onChange={(e) => setMinAlertScore(Number(e.target.value))} className="w-full bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-sm text-slate-900 dark:text-slate-100">
                    <option value={50}>50+ (Broad)</option>
                    <option value={60}>60+ (Recommended)</option>
                    <option value={75}>75+ (High Match)</option>
                  </select>
                </div>
              </div>
              <label className="inline-flex items-center gap-2 cursor-pointer text-xs sm:text-sm font-medium text-slate-700 dark:text-slate-300">
                <input type="checkbox" checked={dailyDigestEnabled} onChange={(e) => setDailyDigestEnabled(e.target.checked)} className="w-4 h-4 rounded text-indigo-600" />
                Enable Daily Morning Digest (Top 3 matches)
              </label>

              <div className="mt-3.5 pt-3.5 border-t border-slate-100 dark:border-slate-800 space-y-2.5">
                <label className="inline-flex items-center gap-2 cursor-pointer text-xs sm:text-sm font-medium text-slate-700 dark:text-slate-300">
                  <input type="checkbox" checked={quietHoursEnabled} onChange={(e) => setQuietHoursEnabled(e.target.checked)} className="w-4 h-4 rounded text-indigo-600" />
                  <Moon className="w-3.5 h-3.5 text-indigo-500" />
                  Quiet Hours (IST) — defer alerts overnight
                </label>
                {quietHoursEnabled && (
                  <div className="grid grid-cols-2 gap-2.5">
                    <div>
                      <label className="block text-[11px] font-semibold text-slate-500 dark:text-slate-400 mb-1">Start (IST)</label>
                      <input type="time" value={quietHoursStart} onChange={(e) => setQuietHoursStart(e.target.value)} className="w-full bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-lg p-1.5 text-xs text-slate-900 dark:text-slate-100" />
                    </div>
                    <div>
                      <label className="block text-[11px] font-semibold text-slate-500 dark:text-slate-400 mb-1">End (IST)</label>
                      <input type="time" value={quietHoursEnd} onChange={(e) => setQuietHoursEnd(e.target.value)} className="w-full bg-white dark:bg-slate-950 border border-slate-200 dark:border-slate-700 rounded-lg p-1.5 text-xs text-slate-900 dark:text-slate-100" />
                    </div>
                  </div>
                )}
              </div>
            </section>

            {/* Resume Upload */}
            <section className="bg-white dark:bg-slate-900 border border-slate-200/80 dark:border-slate-800 rounded-2xl shadow-xs p-4 sm:p-5">
              <div className="flex items-center gap-2 mb-1">
                <FileText className="w-4 h-4 text-indigo-500 shrink-0" />
                <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-slate-100">Resume Context</h2>
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400 mb-3.5">Parsed once and injected cleanly into AI match scoring &amp; Prep.</p>
              
              <div 
                className="border-2 border-dashed border-slate-200 dark:border-slate-700 hover:border-indigo-500 dark:hover:border-indigo-500 rounded-xl p-5 flex flex-col items-center justify-center text-center cursor-pointer bg-slate-50 dark:bg-slate-800/40 mb-3.5"
                onClick={() => fileInputRef.current?.click()}
              >
                <UploadCloud className="w-8 h-8 text-indigo-500 mb-2" />
                <p className="text-xs sm:text-sm text-slate-700 dark:text-slate-300 font-semibold">{uploading ? "Parsing PDF..." : "Click to Upload PDF Resume"}</p>
                <p className="text-slate-400 dark:text-slate-500 text-[11px] mt-0.5">Instant PyMuPDF extraction</p>
                <input type="file" accept=".pdf" className="hidden" ref={fileInputRef} onChange={handleFileUpload} />
              </div>

              {rawResumeText && (
                <div className="space-y-3">
                  <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
                    <button
                      type="button"
                      onClick={() => setShowResumeText((v) => !v)}
                      className="w-full flex items-center justify-between gap-2 px-3 py-2 text-left hover:bg-slate-100/70 dark:hover:bg-slate-900 transition-colors"
                    >
                      <span className="text-[11px] font-semibold text-indigo-600 dark:text-indigo-400 uppercase tracking-wider">
                        Extracted Resume · {rawResumeText.trim().split(/\s+/).filter(Boolean).length} words
                      </span>
                      <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 dark:text-slate-400">
                        {showResumeText ? "Hide" : "Preview"}
                        {showResumeText ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                      </span>
                    </button>
                    {showResumeText && (
                      <div className="px-3 pb-3 pt-1 border-t border-slate-200/70 dark:border-slate-800">
                        <div className="h-28 overflow-y-auto text-[11px] text-slate-600 dark:text-slate-400 font-mono whitespace-pre-wrap pr-2">
                          {rawResumeText}
                        </div>
                      </div>
                    )}
                  </div>

                  {/* ATS Resume Audit Trigger & Report */}
                  <div className="p-3.5 rounded-xl bg-gradient-to-b from-slate-50 to-white dark:from-slate-800/60 dark:to-slate-900/60 border border-slate-200 dark:border-slate-700/80 space-y-3 shadow-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <div className="w-7 h-7 rounded-lg bg-emerald-50 dark:bg-emerald-950/60 border border-emerald-200/80 dark:border-emerald-800 flex items-center justify-center shrink-0">
                          <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
                        </div>
                        <div className="min-w-0">
                          <span className="block text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100 truncate">ATS Resume Checker</span>
                          <span className="block text-[10px] text-slate-500 dark:text-slate-400">Rules + AI quality audit</span>
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleRunAtsAudit(Boolean(atsAudit))}
                        disabled={isAuditing}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 hover:bg-indigo-500 text-white shadow-xs disabled:opacity-50 transition-colors"
                      >
                        {isAuditing ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : atsAudit ? (
                          <RefreshCw className="w-3.5 h-3.5" />
                        ) : (
                          <Sparkles className="w-3.5 h-3.5" />
                        )}
                        <span>{isAuditing ? "Auditing..." : atsAudit ? "Re-run" : "Check ATS Score"}</span>
                      </button>
                    </div>

                    {atsAudit && (
                      <div className="space-y-3 pt-2.5 border-t border-slate-200/80 dark:border-slate-700/60">
                        {/* Score Bar & Verdict */}
                        <div className="p-2.5 rounded-xl bg-white dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800 space-y-2">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-baseline gap-1.5">
                              <span
                                className={`text-lg font-black tabular-nums ${
                                  atsAudit.ats_score >= 75
                                    ? "text-emerald-600 dark:text-emerald-400"
                                    : atsAudit.ats_score >= 55
                                      ? "text-amber-600 dark:text-amber-400"
                                      : "text-rose-600 dark:text-rose-400"
                                }`}
                              >
                                {atsAudit.ats_score}
                              </span>
                              <span className="text-[11px] font-semibold text-slate-400">/ 100 ATS Score</span>
                            </div>
                            <span
                              className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${
                                atsAudit.ats_score >= 75
                                  ? "bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800"
                                  : atsAudit.ats_score >= 55
                                    ? "bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 border-amber-200 dark:border-amber-800"
                                    : "bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-800"
                              }`}
                            >
                              {atsAudit.verdict}
                            </span>
                          </div>
                          <div className="w-full h-2 rounded-full bg-slate-100 dark:bg-slate-800 overflow-hidden">
                            <div
                              className={`h-full rounded-full transition-all duration-500 ${
                                atsAudit.ats_score >= 75
                                  ? "bg-emerald-500"
                                  : atsAudit.ats_score >= 55
                                    ? "bg-amber-500"
                                    : "bg-rose-500"
                              }`}
                              style={{ width: `${Math.min(100, Math.max(4, atsAudit.ats_score))}%` }}
                            />
                          </div>
                          {atsAudit.rule_checks?.length > 0 && (
                            <div className="flex flex-wrap items-center gap-2 text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                              <span className="text-emerald-600 dark:text-emerald-400">
                                {atsAudit.rule_checks.filter((r) => r.status === "pass").length} Passed
                              </span>
                              <span>·</span>
                              <span className="text-amber-600 dark:text-amber-400">
                                {atsAudit.rule_checks.filter((r) => r.status === "warn").length} Warnings
                              </span>
                              <span>·</span>
                              <span className="text-rose-600 dark:text-rose-400">
                                {atsAudit.rule_checks.filter((r) => r.status === "fail").length} Needs Fix
                              </span>
                            </div>
                          )}
                        </div>

                        {/* Compact Segmented Tabs */}
                        <div className="grid grid-cols-3 gap-1 p-1 rounded-xl bg-slate-100 dark:bg-slate-800/80 border border-slate-200/70 dark:border-slate-700/60">
                          {[
                            { id: "overview" as const, label: "Guidelines" },
                            { id: "pros_cons" as const, label: "Pros & Cons" },
                            { id: "improvements" as const, label: "Action Plan" },
                          ].map((tab) => (
                            <button
                              key={tab.id}
                              type="button"
                              onClick={() => setAtsTab(tab.id)}
                              className={`px-2 py-1.5 rounded-lg text-[11px] font-semibold transition-all ${
                                atsTab === tab.id
                                  ? "bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 shadow-xs"
                                  : "text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-200"
                              }`}
                            >
                              {tab.label}
                            </button>
                          ))}
                        </div>

                        {/* Tab 1: Deterministic Rule Checks + Missing Sections */}
                        {atsTab === "overview" && (
                          <div className="space-y-2">
                            {atsAudit.rule_checks?.map((rc, i) => (
                              <div
                                key={i}
                                className="flex items-start gap-2 p-2 rounded-lg bg-white dark:bg-slate-950/60 border border-slate-200/70 dark:border-slate-800 text-[11px]"
                              >
                                {rc.status === "pass" ? (
                                  <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0 mt-0.5" />
                                ) : rc.status === "warn" ? (
                                  <AlertTriangle className="w-3.5 h-3.5 text-amber-500 shrink-0 mt-0.5" />
                                ) : (
                                  <XCircle className="w-3.5 h-3.5 text-rose-500 shrink-0 mt-0.5" />
                                )}
                                <div className="min-w-0">
                                  <span className="font-semibold text-slate-800 dark:text-slate-200">{rc.rule}: </span>
                                  <span className="text-slate-600 dark:text-slate-400">{rc.detail}</span>
                                </div>
                              </div>
                            ))}
                            {atsAudit.missing_sections?.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                                <span className="text-[10px] font-bold uppercase tracking-wider text-rose-600 dark:text-rose-400">Missing:</span>
                                {atsAudit.missing_sections.map((sec, idx) => (
                                  <span
                                    key={idx}
                                    className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800"
                                  >
                                    {sec}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>
                        )}

                        {/* Tab 2: Pros & Cons */}
                        {atsTab === "pros_cons" && (
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[11px]">
                            <div className="p-2.5 rounded-xl bg-emerald-50/70 dark:bg-emerald-950/25 border border-emerald-200/70 dark:border-emerald-800/50 space-y-1.5">
                              <p className="font-bold text-emerald-800 dark:text-emerald-300 flex items-center gap-1">
                                <CheckCircle2 className="w-3.5 h-3.5" />
                                Pros
                              </p>
                              <ul className="space-y-1 text-slate-700 dark:text-slate-300 list-disc pl-3.5">
                                {(atsAudit.pros || []).map((p, i) => (
                                  <li key={i}>{p}</li>
                                ))}
                              </ul>
                            </div>
                            <div className="p-2.5 rounded-xl bg-rose-50/70 dark:bg-rose-950/25 border border-rose-200/70 dark:border-rose-800/50 space-y-1.5">
                              <p className="font-bold text-rose-800 dark:text-rose-300 flex items-center gap-1">
                                <AlertTriangle className="w-3.5 h-3.5" />
                                Cons &amp; Red Flags
                              </p>
                              <ul className="space-y-1 text-slate-700 dark:text-slate-300 list-disc pl-3.5">
                                {(atsAudit.cons || []).map((c, i) => (
                                  <li key={i}>{c}</li>
                                ))}
                              </ul>
                            </div>
                          </div>
                        )}

                        {/* Tab 3: Top Improvements */}
                        {atsTab === "improvements" && (
                          <div className="p-2.5 rounded-xl bg-indigo-50/60 dark:bg-indigo-950/25 border border-indigo-200/70 dark:border-indigo-800/50 text-[11px] space-y-2">
                            <div className="flex items-center justify-between gap-2">
                              <p className="font-bold text-indigo-800 dark:text-indigo-300">Priority Action Plan</p>
                              {atsAudit.top_improvements?.length > 0 && (
                                <button
                                  type="button"
                                  onClick={() => {
                                    navigator.clipboard.writeText(
                                      atsAudit.top_improvements.map((imp, idx) => `${idx + 1}. ${imp}`).join("\n")
                                    );
                                    toast.success("Action plan copied!");
                                  }}
                                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-semibold bg-white dark:bg-slate-900 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-700 hover:bg-indigo-50"
                                >
                                  <Copy className="w-2.5 h-2.5" />
                                  Copy Plan
                                </button>
                              )}
                            </div>
                            <ol className="list-decimal pl-4 space-y-1.5 text-slate-700 dark:text-slate-300">
                              {(atsAudit.top_improvements || []).map((imp, i) => (
                                <li key={i} className="leading-relaxed">{imp}</li>
                              ))}
                            </ol>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Multi-Track Resume Profiles (Max 3) */}
              <div className="mt-4 pt-4 border-t border-slate-100 dark:border-slate-800 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <p className="text-xs font-bold text-slate-800 dark:text-slate-200">Resume Tracks (Max 3)</p>
                    <p className="text-[11px] text-slate-400">Auto-routes jobs to your best-fitting track</p>
                  </div>
                  {resumeTracks.length < 3 && (
                    <button
                      type="button"
                      onClick={() =>
                        setResumeTracks((prev) => [
                          ...prev,
                          { id: `track-${Date.now()}`, name: `Track ${prev.length + 1}`, text: "" },
                        ])
                      }
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-indigo-50 dark:bg-indigo-950/50 text-indigo-600 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 hover:bg-indigo-100 dark:hover:bg-indigo-900/50"
                    >
                      <Plus className="w-3.5 h-3.5" />
                      Add Track
                    </button>
                  )}
                </div>
                {resumeTracks.map((track, idx) => (
                  <div key={track.id} className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-800/50 border border-slate-200 dark:border-slate-700/60 space-y-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        value={track.name}
                        onChange={(e) =>
                          setResumeTracks((prev) =>
                            prev.map((t, i) => (i === idx ? { ...t, name: e.target.value } : t))
                          )
                        }
                        placeholder="e.g. Python AI/Data or Java Backend"
                        className="flex-1 min-w-0 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-lg px-2.5 py-1.5 text-xs font-semibold text-slate-900 dark:text-slate-100"
                      />
                      <button
                        type="button"
                        onClick={() => setResumeTracks((prev) => prev.filter((_, i) => i !== idx))}
                        className="p-1.5 text-slate-400 hover:text-rose-500 rounded-lg shrink-0"
                        title="Remove track"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    <textarea
                      rows={2}
                      value={track.text}
                      onChange={(e) =>
                        setResumeTracks((prev) =>
                          prev.map((t, i) => (i === idx ? { ...t, text: e.target.value } : t))
                        )
                      }
                      placeholder="Paste key skills, projects, and stack for this track..."
                      className="w-full bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-lg p-2 text-xs text-slate-800 dark:text-slate-200 resize-y"
                    />
                  </div>
                ))}
              </div>
            </section>

            {/* Active AI Directive Preview */}
            {synthesis.directive && (
              <section className="bg-white dark:bg-slate-900 border border-slate-200/80 dark:border-slate-800 rounded-2xl shadow-xs p-4 sm:p-5">
                <div className="flex items-center justify-between gap-2 mb-2">
                  <div className="flex items-center gap-2">
                    <Bot className="w-4 h-4 text-rose-500 shrink-0" />
                    <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100">Active AI Filter Directive</h2>
                  </div>
                  <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300">Live</span>
                </div>
                <div className="h-28 overflow-y-auto text-[11px] text-slate-600 dark:text-slate-400 font-mono whitespace-pre-wrap bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-xl p-3">
                  {synthesis.directive}
                </div>
              </section>
            )}
          </div>
        </div>

        {/* Mobile Sticky Action Bar */}
        <div className="md:hidden fixed bottom-0 left-0 right-0 p-3 bg-white/95 dark:bg-slate-950/95 backdrop-blur-md border-t border-slate-200 dark:border-slate-800 grid grid-cols-2 gap-2 z-30">
          <button
            type="button"
            onClick={handleQuickSave}
            disabled={isSaving}
            className="flex items-center justify-center gap-1.5 py-2.5 px-3 rounded-xl text-xs font-semibold bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-100 border border-slate-200 dark:border-slate-700 disabled:opacity-50"
          >
            {isSaving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
            Save
          </button>
          <button
            type="button"
            onClick={handleGenerateDirective}
            className="flex items-center justify-center gap-1.5 py-2.5 px-3 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm"
          >
            <Sparkles className="w-4 h-4" />
            Compile AI
          </button>
        </div>
      </main>
      
      {/* AI Modal */}
      {isModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
          <div className="absolute inset-0 bg-black/50 backdrop-blur-sm" onClick={() => !isSynthesizing && setIsModalOpen(false)}></div>
          
          <div className="relative w-full max-w-3xl bg-white dark:bg-slate-900 border border-slate-100 dark:border-slate-800 shadow-2xl rounded-2xl overflow-hidden flex flex-col max-h-[90vh]">
            {isSynthesizing ? (
              <div className="flex flex-col items-center justify-center p-8 sm:p-20 text-indigo-500">
                <Bot className="w-12 h-12 sm:w-16 sm:h-16 mb-4 sm:mb-6 animate-pulse" />
                <h3 className="text-xl sm:text-2xl font-bold text-slate-900 dark:text-white mb-2 text-center">Compiling Persona</h3>
                <p className="text-slate-500 dark:text-slate-400 text-center text-sm max-w-md">Gemini Flash is analyzing your preferences and resume to build a strict filtering directive...</p>
              </div>
            ) : (
              <>
                <div className="p-4 sm:p-6 border-b border-slate-100 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/50">
                  <h3 className="text-lg sm:text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
                    <Bot className="w-5 h-5 text-indigo-500" />
                    AI Persona Compiled
                  </h3>
                </div>
                
                <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-5 sm:space-y-6">
                  <div>
                    <h4 className="text-xs sm:text-sm font-semibold text-emerald-600 dark:text-emerald-400 mb-2 uppercase tracking-wider">Human Summary</h4>
                    <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5 sm:p-4 text-slate-700 dark:text-slate-300 text-xs sm:text-sm leading-relaxed">
                      {Array.isArray(synthesis.summary) ? synthesis.summary.map((para, i) => (
                        <p key={i} className="mb-3 last:mb-0">{para}</p>
                      )) : <p>{synthesis.summary}</p>}
                    </div>
                  </div>
                  
                  <div>
                    <h4 className="text-xs sm:text-sm font-semibold text-rose-600 dark:text-rose-400 mb-2 uppercase tracking-wider">Strict AI Directive</h4>
                    <div className="bg-slate-50 dark:bg-slate-950 border border-rose-200 dark:border-rose-900/30 rounded-lg p-3.5 sm:p-4 text-slate-700 dark:text-slate-300 text-xs sm:text-sm leading-relaxed whitespace-pre-wrap font-mono">
                      {synthesis.directive}
                    </div>
                  </div>
                </div>

                <div className="p-4 sm:p-6 border-t border-slate-100 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/50">
                  <div className="flex flex-col sm:flex-row gap-2 sm:gap-3 mb-3 sm:mb-4">
                    <input 
                      type="text" 
                      value={feedback}
                      onChange={e => setFeedback(e.target.value)}
                      placeholder="Make an adjustment... (e.g. 'Allow entry-level roles')"
                      className="flex-1 bg-transparent border border-slate-200 dark:border-slate-700 rounded-xl px-3.5 sm:px-4 py-2.5 text-slate-900 dark:text-slate-100 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500 text-sm"
                      onKeyDown={e => e.key === 'Enter' && handleRefine()}
                    />
                    <button 
                      onClick={handleRefine}
                      disabled={isRefining || !feedback.trim()}
                      className="px-4 py-2.5 bg-slate-200 hover:bg-slate-300 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-900 dark:text-white rounded-xl transition-colors disabled:opacity-50 flex items-center justify-center gap-2 text-sm font-medium border border-slate-300 dark:border-slate-700"
                    >
                      {isRefining ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
                      Refine
                    </button>
                  </div>
                  
                  <button
                    onClick={handleConfirmAndActivate}
                    disabled={isSaving}
                    className="w-full py-3.5 bg-indigo-600 hover:bg-indigo-500 text-white rounded-xl font-bold transition-all shadow-md flex items-center justify-center gap-2"
                  >
                    {isSaving ? <Loader2 className="w-5 h-5 animate-spin" /> : <Check className="w-5 h-5" />}
                    Confirm & Activate Filter
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
