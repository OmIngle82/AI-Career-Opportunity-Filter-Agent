-- Ensure uuid-ossp extension is enabled for uuid_generate_v4()
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- Drop existing tables to recreate cleanly
DROP TABLE IF EXISTS ingestion_logs CASCADE;
DROP TABLE IF EXISTS opportunities CASCADE;
DROP TABLE IF EXISTS user_schedules CASCADE;
DROP TABLE IF EXISTS user_profiles CASCADE;

-- user_profiles table
CREATE TABLE user_profiles (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id VARCHAR(255) UNIQUE NOT NULL DEFAULT 'default_user',
    -- Legacy / Deprecated Columns
    goals TEXT,
    preferred_stipend_min INTEGER,
    learning_focus TEXT,
    resume_text TEXT,
    target_locations TEXT,
    tech_stack TEXT,
    active_commitments TEXT,
    
    -- V2 Columns
    raw_resume_text TEXT,
    form_preferences JSONB,
    ai_filter_directive TEXT,

    -- Student-First V3 Columns
    graduation_batch TEXT,
    degree_branch TEXT,
    experience_level TEXT,
    target_exam_tracks TEXT[],
    telegram_chat_id TEXT,
    min_alert_score INTEGER DEFAULT 60,
    daily_digest_enabled BOOLEAN DEFAULT TRUE,
    muted_keywords TEXT[] DEFAULT '{}',
    resume_tracks JSONB DEFAULT '[]'::jsonb,
    quiet_hours_enabled BOOLEAN DEFAULT FALSE,
    quiet_hours_start TEXT DEFAULT '23:00',
    quiet_hours_end TEXT DEFAULT '07:00',
    resume_ats_audit JSONB,
    
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- user_schedules table
CREATE TABLE user_schedules (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id VARCHAR(255) REFERENCES user_profiles(user_id) ON DELETE CASCADE,
    event_name VARCHAR(255) NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- opportunities table
CREATE TABLE opportunities (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    title VARCHAR(255) NOT NULL,
    company VARCHAR(255),
    description TEXT,
    source_url TEXT,
    apply_url TEXT,
    match_score INTEGER,
    schedule_conflict BOOLEAN,
    schedule_conflict_reason TEXT,
    legitimacy_score INTEGER,
    pros JSONB,
    cons JSONB,
    raw_text TEXT NOT NULL,
    source_name VARCHAR(255),
    source_tier VARCHAR(50) CHECK (source_tier IN ('TIER_1_TRUSTED', 'TIER_2_GENERIC')),
    status VARCHAR(50) DEFAULT 'INBOX',
    cold_outreach_draft TEXT,
    telegram_notified BOOLEAN DEFAULT FALSE,
    deadline_reminded BOOLEAN DEFAULT FALSE,
    application_deadline TIMESTAMPTZ,
    exam_date TIMESTAMPTZ,
    stipend_or_ctc TEXT,
    eligible_batches TEXT[],
    is_official_source BOOLEAN DEFAULT FALSE,
    prep_analysis JSONB,
    pipeline_stage TEXT DEFAULT 'APPLIED',
    applied_at TIMESTAMPTZ,
    next_event_date TIMESTAMPTZ,
    user_notes TEXT,
    followup_reminded BOOLEAN DEFAULT FALSE,
    event_reminded BOOLEAN DEFAULT FALSE,
    matched_resume_track TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- Phase 3.7: Sources Management
CREATE TABLE public.sources (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    url_or_identifier TEXT NOT NULL,
    source_type VARCHAR(50) CHECK (source_type IN ('WEB', 'TELEGRAM', 'ATS')),
    source_tier VARCHAR(50) CHECK (source_tier IN ('TIER_1_TRUSTED', 'TIER_2_GENERIC')),
    css_selector VARCHAR DEFAULT '',
    last_synced_at TIMESTAMPTZ,
    consecutive_failures INTEGER DEFAULT 0,
    last_error TEXT,
    is_paused BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- ingestion_logs table
CREATE TABLE ingestion_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    source_name VARCHAR(255) NOT NULL,
    status VARCHAR(50) NOT NULL,
    message TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- system_state table
CREATE TABLE public.system_state (
    id VARCHAR(255) PRIMARY KEY DEFAULT 'singleton',
    last_sync_timestamp TIMESTAMP WITH TIME ZONE,
    last_deep_crawl_timestamp TIMESTAMP WITH TIME ZONE,
    last_exam_radar_timestamp TIMESTAMPTZ,
    last_digest_timestamp TIMESTAMPTZ,
    last_ats_sync_timestamp TIMESTAMPTZ,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- Phase 3.8: Automatic Opportunity Retention Policy (30-day Purge)
CREATE OR REPLACE FUNCTION delete_expired_opportunities(retention_days INT DEFAULT 30)
RETURNS INT AS $$
DECLARE
    deleted_count INT;
BEGIN
    DELETE FROM public.opportunities
    WHERE created_at < (timezone('utc'::text, now()) - (retention_days || ' days')::INTERVAL);
    GET DIAGNOSTICS deleted_count = ROW_COUNT;
    RETURN deleted_count;
END;
$$ LANGUAGE plpgsql;

-- Optional: If pg_cron extension is enabled on Supabase, schedule it daily at 03:00 UTC:
-- SELECT cron.schedule('purge-expired-opportunities', '0 3 * * *', 'SELECT delete_expired_opportunities(30);');

-- Idempotent additive migrations for existing databases
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS muted_keywords TEXT[] DEFAULT '{}';
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS pipeline_stage TEXT DEFAULT 'APPLIED';
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS applied_at TIMESTAMPTZ;
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS next_event_date TIMESTAMPTZ;
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS user_notes TEXT;
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS followup_reminded BOOLEAN DEFAULT FALSE;
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS event_reminded BOOLEAN DEFAULT FALSE;
ALTER TABLE public.sources ADD COLUMN IF NOT EXISTS last_synced_at TIMESTAMPTZ;
ALTER TABLE public.sources ADD COLUMN IF NOT EXISTS consecutive_failures INTEGER DEFAULT 0;
ALTER TABLE public.sources ADD COLUMN IF NOT EXISTS last_error TEXT;
ALTER TABLE public.sources ADD COLUMN IF NOT EXISTS is_paused BOOLEAN DEFAULT FALSE;
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS resume_tracks JSONB DEFAULT '[]'::jsonb;
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS quiet_hours_enabled BOOLEAN DEFAULT FALSE;
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS quiet_hours_start TEXT DEFAULT '23:00';
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS quiet_hours_end TEXT DEFAULT '07:00';
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS resume_ats_audit JSONB;
ALTER TABLE public.opportunities ADD COLUMN IF NOT EXISTS matched_resume_track TEXT;

-- Talk to Agent Co-Pilot (Phase 1)
CREATE TABLE IF NOT EXISTS public.agent_conversations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    title TEXT DEFAULT 'Career Co-Pilot',
    memory_summary TEXT DEFAULT '',
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.agent_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES public.agent_conversations(id) ON DELETE CASCADE,
    user_id UUID NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    actions_taken JSONB DEFAULT '[]'::jsonb,
    ui_commands JSONB DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Talk to Agent Co-Pilot (Phase 3): Autonomous Search Schedules
CREATE TABLE IF NOT EXISTS public.agent_search_schedules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    label TEXT NOT NULL,
    query TEXT NOT NULL,
    location TEXT DEFAULT '',
    source_mode TEXT DEFAULT 'web_only',
    interval_hours INTEGER DEFAULT 24,
    enabled BOOLEAN DEFAULT TRUE,
    last_run_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Local Agent Evolution (Phase B): Cloud-to-Local Distillation Feedback Loop
CREATE TABLE IF NOT EXISTS public.agent_routing_examples (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL,
    normalized_text TEXT NOT NULL,
    intent_label TEXT NOT NULL,
    tool_name TEXT,
    extracted_slots JSONB DEFAULT '{}'::jsonb,
    source TEXT NOT NULL DEFAULT 'tier1_llm',
    user_feedback SMALLINT DEFAULT 0,
    hit_count INTEGER DEFAULT 1,
    promoted_to_local BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_routing_user_norm
    ON public.agent_routing_examples (user_id, normalized_text);
