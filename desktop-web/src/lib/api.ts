export interface PrepAnalysis {
  matching_strengths: string[];
  missing_skills_or_topics: string[];
  prep_checklist: string[];
  estimated_prep_focus: string;
  tailored_bullets?: string[];
}

export type PipelineStage = 'APPLIED' | 'OA' | 'INTERVIEW' | 'OFFER' | 'REJECTED';

export interface Opportunity {
  id: string;
  title: string;
  company: string;
  description: string;
  source_url: string;
  apply_url?: string;
  match_score: number;
  schedule_conflict: boolean;
  schedule_conflict_reason: string;
  legitimacy_score: number;
  pros: string[];
  cons: string[];
  category?: string;
  tags?: string[];
  raw_text: string;
  created_at: string;
  status?: 'INBOX' | 'SAVED' | 'APPLIED' | 'DISMISSED';
  cold_outreach_draft?: string;
  application_deadline?: string | null;
  exam_date?: string | null;
  stipend_or_ctc?: string | null;
  eligible_batches?: string[] | null;
  is_official_source?: boolean;
  prep_analysis?: PrepAnalysis | null;
  pipeline_stage?: PipelineStage;
  applied_at?: string | null;
  next_event_date?: string | null;
  user_notes?: string | null;
  matched_resume_track?: string | null;
}

export interface ResumeTrack {
  id: string;
  name: string;
  text: string;
  summary?: string;
}

export interface OpportunitiesInsights {
  funnel: {
    total_applied: number;
    applied: number;
    oa: number;
    interview: number;
    offer: number;
    rejected: number;
  };
  top_missing_skills: { keyword: string; count: number }[];
}

export const API_BASE_URL = 
  process.env.NEXT_PUBLIC_API_URL || 
  (typeof window !== "undefined" && (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1")
    ? "http://localhost:8000"
    : "https://ai-career-opportunity-filter-agent.onrender.com");

// A wrapper for fetch that automatically adds auth headers and handles 401s
export async function apiFetch(endpoint: string, options: RequestInit = {}): Promise<Response> {
  const headers = new Headers(options.headers || {});
  
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("token");
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
  }

  const res = await fetch(`${API_BASE_URL}${endpoint}`, {
    ...options,
    headers,
  });

  if (res.status === 401 && typeof window !== "undefined") {
    localStorage.removeItem("token");
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.href = "/login";
  }

  return res;
}

export async function fetchOpportunities(includeLowMatches = false): Promise<Opportunity[]> {
  try {
    const res = await apiFetch(`/opportunities?include_low_matches=${includeLowMatches}`, {
      cache: "no-store", 
      signal: AbortSignal.timeout(30000)
    });
    
    if (!res.ok) {
      throw new Error(`Failed to fetch opportunities: ${res.statusText}`);
    }
    
    const data = await res.json();
    return data.opportunities || [];
  } catch (error) {
    console.error("Error fetching opportunities:", error);
    throw error;
  }
}

export async function updateOpportunityStatus(
  id: string, 
  status: 'INBOX' | 'SAVED' | 'APPLIED' | 'DISMISSED'
): Promise<Opportunity> {
  const res = await apiFetch(`/opportunities/${id}/status`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status })
  });
  if (!res.ok) throw new Error("Failed to update status");
  const data = await res.json();
  return data.opportunity;
}

export type OutreachTone = 'linkedin_dm' | 'referral_request' | 'cold_email';

export async function generateColdOutreach(
  id: string,
  tone: OutreachTone = 'linkedin_dm',
  forceRefresh = false
): Promise<string> {
  const res = await apiFetch(`/opportunities/${id}/outreach`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tone, force_refresh: forceRefresh })
  });
  if (!res.ok) throw new Error("Failed to generate outreach pitch");
  const data = await res.json();
  return data.draft;
}

export async function generatePrepAnalysis(id: string, forceRefresh = false): Promise<PrepAnalysis> {
  const res = await apiFetch(`/opportunities/${id}/prep`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ force_refresh: forceRefresh })
  });
  if (!res.ok) throw new Error("Failed to generate prep analysis");
  const data = await res.json();
  return data.prep;
}

export async function cleanupInbox(): Promise<{ cleaned_count: number }> {
  const res = await apiFetch(`/opportunities/cleanup`, { method: "POST" });
  if (!res.ok) throw new Error("Failed to clean inbox");
  return res.json();
}

export interface SourceItem {
  id: string;
  name: string;
  url_or_identifier: string;
  source_type: 'WEB' | 'TELEGRAM' | 'ATS';
  source_tier: string;
  last_synced_at?: string | null;
  consecutive_failures?: number;
  last_error?: string | null;
  is_paused?: boolean;
}

export interface TestAtsResult {
  platform: string;
  company: string;
  sample_count: number;
  sample_titles: string[];
}

export async function fetchSources(): Promise<SourceItem[]> {
  const res = await apiFetch(`/sources`);
  if (!res.ok) throw new Error("Failed to fetch sources");
  const data = await res.json();
  return data.sources || [];
}

export async function deleteSource(id: string): Promise<void> {
  const res = await apiFetch(`/sources/${id}`, { method: "DELETE" });
  if (!res.ok) throw new Error("Failed to delete source");
}

export async function resetSourceHealth(id: string): Promise<SourceItem> {
  const res = await apiFetch(`/sources/${id}/reset`, { method: "POST" });
  if (!res.ok) throw new Error("Failed to reset source");
  const data = await res.json();
  return data.source;
}

export async function sendTestTelegramAlert(telegramChatId?: string): Promise<{ ok: boolean; message: string }> {
  const res = await apiFetch(`/profile/test-telegram`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ telegram_chat_id: telegramChatId || undefined }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to send test Telegram alert");
  }
  return res.json();
}

export async function testAtsUrl(url: string): Promise<TestAtsResult> {
  const res = await apiFetch(`/sources/test-ats`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url })
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to test ATS URL");
  }
  return res.json();
}

export async function syncAtsNow(): Promise<{ message: string }> {
  const res = await apiFetch(`/sync-ats`, { method: "POST" });
  if (!res.ok) throw new Error("Failed to start ATS sync");
  return res.json();
}

export interface CuratedAtsCompany {
  name: string;
  platform: string;
  url: string;
  category: string;
}

export async function fetchCuratedAts(): Promise<CuratedAtsCompany[]> {
  const res = await apiFetch(`/sources/curated-ats`);
  if (!res.ok) throw new Error("Failed to fetch curated ATS directory");
  const data = await res.json();
  return data.companies || [];
}

export async function captureManualOpportunity(payload: {
  url?: string;
  raw_text?: string;
}): Promise<{ message: string; opportunity: Opportunity }> {
  const res = await apiFetch(`/opportunities/manual`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to capture opportunity");
  }
  return res.json();
}

export async function updateOpportunityCrm(
  opportunityId: string,
  payload: {
    pipeline_stage?: PipelineStage;
    next_event_date?: string | null;
    user_notes?: string | null;
  }
): Promise<Opportunity> {
  const res = await apiFetch(`/opportunities/${opportunityId}/crm`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to update CRM details");
  }
  const data = await res.json();
  return data.opportunity;
}

export async function generateTailoredBullets(
  opportunityId: string,
  forceRefresh = false
): Promise<{ bullets: string[]; cached: boolean }> {
  const res = await apiFetch(`/opportunities/${opportunityId}/tailor-bullets`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ force_refresh: forceRefresh }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to tailor resume bullets");
  }
  return res.json();
}

export async function fetchOpportunitiesInsights(): Promise<OpportunitiesInsights> {
  const res = await apiFetch(`/opportunities/insights`);
  if (!res.ok) throw new Error("Failed to fetch insights");
  return res.json();
}

export interface ResumeRuleCheck {
  rule: string;
  status: "pass" | "warn" | "fail";
  detail: string;
}

export interface ResumeAtsAudit {
  ats_score: number;
  verdict: string;
  pros: string[];
  cons: string[];
  missing_sections: string[];
  top_improvements: string[];
  rule_checks: ResumeRuleCheck[];
  resume_hash?: string;
}

export async function runResumeAtsAudit(
  resumeText?: string,
  forceRefresh = false
): Promise<{ audit: ResumeAtsAudit; cached: boolean }> {
  const res = await apiFetch(`/profile/resume-audit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      resume_text: resumeText || undefined,
      force_refresh: forceRefresh,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to audit resume");
  }
  return res.json();
}

export interface AgentUiCommand {
  type: "highlight_opportunity" | "switch_tab" | "refresh_feed";
  id?: string;
  tab?: "INBOX" | "SAVED" | "APPLIED" | "DISMISSED" | "ALL";
}

export interface AgentOppRef {
  id: string;
  title: string;
  company: string;
  match_score: number;
  status?: "INBOX" | "SAVED" | "APPLIED" | "DISMISSED";
}

export interface AgentConfirmationRequest {
  action: string;
  params: Record<string, unknown>;
  title?: string;
  description?: string;
}

export interface AgentSuggestedAction {
  label: string;
  message: string;
}

export interface AgentMessage {
  id?: string;
  role: "user" | "assistant" | "system";
  content: string;
  actions_taken?: string[];
  ui_commands?: AgentUiCommand[];
  opportunities_referenced?: AgentOppRef[];
  suggested_actions?: AgentSuggestedAction[];
  confirmation_required?: AgentConfirmationRequest | null;
  confirmation_resolved?: "confirmed" | "cancelled";
  handled_by?: string;
  route_tier?: "tier0_local" | "tier05_distilled" | "tier07_local_ml" | "tier0_cache" | "tier1_cloud";
  message_id?: string | null;
  user_feedback?: 1 | -1;
}

export interface AgentChatResponse {
  reply: string;
  actions_taken: string[];
  ui_commands: AgentUiCommand[];
  opportunities_referenced: AgentOppRef[];
  suggested_actions?: AgentSuggestedAction[];
  confirmation_required?: AgentConfirmationRequest | null;
  conversation_id?: string | null;
  handled_by?: string;
  route_tier?: "tier0_local" | "tier05_distilled" | "tier07_local_ml" | "tier0_cache" | "tier1_cloud";
  message_id?: string | null;
}

export interface AgentStats {
  tier0_local: number;
  tier05_distilled: number;
  tier07_local_ml: number;
  tier0_cache: number;
  tier1_cloud: number;
  total_turns: number;
  local_hit_rate_pct: number;
  est_tokens_saved: number;
}

export async function fetchAgentStats(): Promise<AgentStats> {
  const res = await apiFetch(`/agent/stats`);
  if (!res.ok) throw new Error("Failed to load agent stats");
  return res.json();
}

export interface OfficialExamTrackerItem {
  family: string;
  title: string;
  organization: string;
  official_url: string;
  backup_url?: string;
  status_label: "OPEN" | "OPENING_SOON" | "UPCOMING" | "CLOSED" | "NOT_RELEASED";
  registration_start?: string | null;
  application_deadline?: string | null;
  exam_date?: string | null;
  stipend_or_ctc?: string | null;
  notes?: string | null;
}

export async function fetchOfficialExamTracker(): Promise<OfficialExamTrackerItem[]> {
  const res = await apiFetch(`/exams/tracker`);
  if (!res.ok) throw new Error("Failed to load official exam tracker");
  const data = await res.json();
  return data.exams || [];
}

export async function fetchAgentHistory(): Promise<{ conversation?: { id?: string }; messages: AgentMessage[] }> {
  const res = await apiFetch(`/agent/history`);
  if (!res.ok) throw new Error("Failed to load agent history");
  return res.json();
}

export async function sendAgentChat(message: string, forceCloud = false): Promise<AgentChatResponse> {
  const res = await apiFetch(`/agent/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, force_cloud: forceCloud }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Agent failed to respond");
  }
  return res.json();
}

export async function sendAgentFeedback(messageId: string, feedback: 1 | -1): Promise<void> {
  const res = await apiFetch(`/agent/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message_id: messageId, feedback }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to record feedback");
  }
}

export async function confirmAgentAction(payload: {
  conversation_id?: string | null;
  action: string;
  params: Record<string, unknown>;
  approved: boolean;
}): Promise<AgentChatResponse> {
  const res = await apiFetch(`/agent/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to confirm action");
  }
  return res.json();
}

export async function uploadAgentResume(
  file: File,
  conversationId?: string | null,
  trackName?: string
): Promise<AgentChatResponse> {
  const form = new FormData();
  form.append("file", file);
  if (conversationId) form.append("conversation_id", conversationId);
  if (trackName) form.append("track_name", trackName);

  const res = await apiFetch(`/agent/upload-resume`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to upload resume PDF");
  }
  return res.json();
}

export async function resetAgentChat(): Promise<void> {
  const res = await apiFetch(`/agent/reset`, { method: "POST" });
  if (!res.ok) throw new Error("Failed to reset chat");
}
