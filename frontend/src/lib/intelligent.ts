export type Tier = 'ready' | 'uncertain' | 'human' | 'grouped';
type Word = {
  id: number;
  lemma: string;
  sources?: {
    page_id: number;
    title: string;
    pdf_page: number;
    surface: string;
    context: string;
  }[];
  references?: { id: number; title: string; pdf_page: number; surface: string }[];
  senses?: { id: number; meaning: string }[];
};
export type Row = {
  key: string;
  category: string;
  label: string;
  source: string | null;
  id: number;
  operation: string;
  model: string;
  reason: string;
  confidence: string;
  selectable: boolean;
  manual?: string[];
  issue: string;
  effect?: string;
  tier: Tier;
  previous: { audit: string; action: string; reason: string; model: string }[];
  combined?: { key: string; note: string; reason: string }[];
  evidence: {
    word?: Word;
    words?: Word[];
    parent?: Word;
    sources?: { page_id: number; title: string; pdf_page: number; context: string }[];
  };
  proposal: {
    kind?: string;
    family?: string;
    parent_label?: string;
    prefix?: string;
    branch?: string;
    note?: string;
    reason?: string;
    meanings?: (string | null)[];
    existing?: { usage_note: string; prefix: string; branch: string };
  } | null;
  path?: { source_label: string; target_label: string; relations: number[]; proposals: string[] }[];
  advice?: {
    model: string;
    answer: { action: string; confidence: string; reason: string };
    references: Record<string, { reading: string; pos: string }[]>;
  };
  option?: unknown;
};
export type Job = {
  id: string;
  status: string;
  phase: string;
  created: number;
  updated: number;
  error: string;
  config: { categories: string[]; title?: string; escalate: boolean; model: string };
  confirmation: string;
  revision: string;
  count: number;
  remaining: number;
  promoted?: boolean;
  applied?: number;
  backup?: string;
  book?: {
    pages: number;
    total_new_rows: number;
    uncertain_form_reviews: number;
    sample: { pdf_page: number; printed_page: number | null; excerpt: string }[];
    new_rows: Record<string, number>;
  };
  progress?: { completed: number; total: number; reused: number };
  summary: {
    total: number;
    reused: number;
    ready: number;
    uncertain: number;
    human: number;
    grouped: number;
  };
  report?: {
    rows: Row[];
    selected: string[];
    corrections: { id: number; old: string; new: string; issue: string }[];
  };
};
export type Index = { jobs: Job[]; online: boolean };
