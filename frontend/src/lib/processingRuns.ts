export type ProcessingRun = {
  id: string;
  task: string;
  workspace: string | null;
  model: string | null;
  requested_model?: string | null;
  active_model?: string | null;
  state: string;
  completed: number;
  total: number | null;
  stage: string | null;
  updated_at: number;
  retry_at: number | null;
  events: { at: number; message: string }[] | null;
  next: string | null;
};

const stateLabels: Record<string, { label: string; tone: string }> = {
  running: { label: 'Running', tone: 'badge-info' },
  waiting: { label: 'Waiting for provider', tone: 'badge-warning' },
  completed: { label: 'Run completed', tone: 'badge-success' },
  paused: { label: 'Paused · resumable', tone: 'badge-warning' },
  interrupted: { label: 'Interrupted · resumable', tone: 'badge-warning' },
  failed: { label: 'Failed · resumable', tone: 'badge-error' },
  stopped_or_unreachable: { label: 'Stopped or unreachable', tone: 'badge-warning' },
};

export function runState(state: string) {
  return stateLabels[state] ?? { label: state.replaceAll('_', ' '), tone: 'badge-ghost' };
}

export const isActive = (run: ProcessingRun) => ['running', 'waiting'].includes(run.state);

export function runProgress(run: ProcessingRun) {
  if (run.total === null || !Number.isFinite(run.total) || run.total < 0) return null;
  const total = run.total;
  const completed = Math.min(total, Math.max(0, run.completed ?? 0));
  return {
    completed,
    total,
    remaining: total - completed,
    percent: total === 0 ? 100 : Math.floor((completed / total) * 100),
  };
}

export function groupRuns(runs: ProcessingRun[]) {
  const ordered = [...runs].sort((a, b) => b.id.localeCompare(a.id));
  const latest: ProcessingRun[] = [];
  const history: ProcessingRun[] = [];
  const seen = new Set<string>();
  for (const run of ordered) {
    const key = JSON.stringify([run.task, run.workspace]);
    if (!seen.has(key) || isActive(run)) latest.push(run);
    else history.push(run);
    seen.add(key);
  }
  return {
    active: latest.filter(isActive),
    recent: latest.filter((run) => !isActive(run)),
    history,
  };
}

const stageLabels: Record<string, string> = {
  'word-families': 'Word families and prefix branches',
  'quality-evidence': 'Textbook evidence',
  'quality-examples': 'Examples and usage patterns',
  'lexical-senses': 'Lexical senses',
  relationships: 'Lexical relationships',
  constructions: 'Construction extraction',
  paronyms: 'Paronym audit',
};

export function stageLabel(stage: string) {
  return stageLabels[stage] ?? stage.replaceAll(/[-_]/g, ' ');
}

export function dateLabel(timestamp: number | null) {
  return timestamp && Number.isFinite(timestamp)
    ? new Date(timestamp * 1000).toLocaleString()
    : '—';
}
