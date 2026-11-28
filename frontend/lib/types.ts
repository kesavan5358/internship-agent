export type Job = {
  id: number;
  company: string;
  title: string;
  location: string;
  description: string;
  apply_url: string;
  status: string;
  filtered_reason: string | null;
  match: null | {
    score: number;
    reasoning: string;
    matched: string[];
    missing: string[];
    breakdown: {
      domain?: string;
      review_reasons?: string[];
      required_skills?: string[];
      preferred_skills?: string[];
      exclusions?: string[];
      factors?: Record<string, number>;
    };
    eligibility: string;
  };
};
export type Fact = {
  id: number;
  kind: string;
  text: string;
  confirmed: boolean;
  data: Record<string, unknown>;
};
export type Answer = {
  key: string;
  question_pattern: string;
  answer: string;
  sensitive: boolean;
};
export type TaskDocument = {
  id: number;
  kind: string;
  version: number;
  status: string;
  latest: boolean;
};

export type TaskJob = {
  id: number;
  company: string;
  title: string;
};

export type Task = {
  id: number;
  task: string;
  system: string;
  prompt: string;
  schema: Record<string, unknown>;
  created_at?: string;
  document?: TaskDocument | null;
  job?: TaskJob | null;
  last_error?: string | null;
};
export type Doc = {
  id: number;
  kind: string;
  version: number;
  status: string;
  change_summary: string;
  payload: unknown;
  factcheck: Record<string, unknown>;
  downloads: Record<string, string>;
};
export type Application = {
  id: number;
  job_id: number;
  status: string;
  company: string;
  role: string;
  location: string;
  application_url: string;
  score: number | null;
  applied_at: string | null;
  interview_status: string;
  followup_at: string | null;
  notes: string;
};

export type ReviewPreviewField = {
  key: string;
  label: string;
  required: boolean;
  value: string;
  source: string;
};

export type ReviewPreviewFile = {
  field: string;
  kind: string;
  document_id: number;
  sha256: string;
};

export type ReviewPreview = {
  id: number;
  adapter: string;
  apply_url: string;
  fields: ReviewPreviewField[];
  files: ReviewPreviewFile[];
  payload_sha256: string;
  blocker: string | null;
  has_screenshot: boolean;
};

export type ReviewItem = {
  application_id: number;
  status: string;
  job: {
    id: number;
    title: string;
    company: string;
    location?: string;
    apply_url: string;
  };
  score: number | null;
  cv_doc_id: number | null;
  cover_doc_id: number | null;
  preview: ReviewPreview | null;
};

export type NeedsYouItem = {
  application_id: number;
  status: string;
  job: {
    id: number;
    title: string;
    company: string;
    location?: string;
    apply_url: string;
  };
  reason: string;
  preview: ReviewPreview | null;
};

export type AppliedItem = {
  application_id: number;
  status: string;
  applied_at: string | null;
  job: {
    id: number;
    title: string;
    company: string;
    location?: string;
    apply_url: string;
  };
  has_receipt: boolean;
};

export type ApplyStatus = {
  running: boolean;
  last_results: Array<{
    application_id: number;
    outcome: string;
    reason: string;
  }>;
};

export type SettingsData = {
  matching: {
    nationality: string;
    paid_only: boolean;
    ai_min_score: number;
    match_weights: Record<string, number>;
  };
  application: {
    mode: "review" | "auto";
    auto_min_score: number;
    daily_cap: number;
    enabled_adapters: string[];
    paused?: boolean;
    min_gap_seconds?: number;
  };
  retention_days: number;
  providers: string[];
  unpaid_changes_only_by_user: boolean;
};


export type DiscoveryStatus = {
  status: "idle" | "running" | "completed" | "partial" | "failed" | "disabled";
  discovery_running?: boolean;
  current_source?: string | null;
  created: number;
  duplicates: number;
  evaluated: number;
  unscored: number;
  errors: { error: string; job_id?: number; source?: string }[];
  sources: { name: string; status: string; fetched: number; created: number;
    duplicates: number; evaluated: number; eligible: number; review: number; excluded: number; errors: string[] }[];
};

export type RescoreStatus = {
  run_id: string;
  next_after_id: number;
  max_id: number;
  evaluated: number;
  remaining: number;
  status: "running" | "partial" | "completed";
  errors: { job_id: number; error: string }[];
};

export type ManualEmployer = {
  name: string;
  careers_url: string;
  checked_date: string;
  notes: string;
};
