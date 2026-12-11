<script lang="ts">
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  type Run = {
    id: string;
    task: string;
    workspace: string;
    model: string;
    state: string;
    completed: number;
    total: number | null;
    stage: string | null;
    updated_at: number;
    retry_at: number | null;
    events: { at: number; message: string }[];
    next: string | null;
  };
  let runs = $state<Run[]>([]),
    error = $state('');
  async function load() {
    try {
      runs = (await request<{ runs: Run[] }>('/api/processing-status')).runs;
      error = '';
    } catch (e) {
      error = errorMessage(e);
    }
  }
  onMount(() => {
    void load();
    const timer = setInterval(() => void load(), 10000);
    return () => clearInterval(timer);
  });
</script>

<svelte:head><title>Processing | Ruslex</title></svelte:head>
<h2 class="text-3xl font-bold mb-4">Processing</h2>
<p class="mb-5">Scans, staged proposals, and saved dictionary changes are separate steps.</p>
<button class="btn btn-outline btn-sm mb-4" onclick={load}>Refresh</button>
{#if error}<p class="alert alert-error" role="alert">{error}</p>{/if}
{#each runs as run}<section class="surface p-5 mb-4 space-y-3">
    <h3 class="font-bold">{run.task} · {run.workspace}</h3>
    <p>{run.state.replaceAll('_', ' ')} · {run.completed}/{run.total ?? '—'} · {run.stage ?? ''}</p>
    {#if run.total}<progress class="progress progress-primary" value={run.completed} max={run.total}
      ></progress>{/if}
    <p class="text-sm opacity-65">
      Last update {new Date(run.updated_at * 1000).toLocaleString()} · {run.model}
    </p>
    {#if run.retry_at}<p>
        Next provider retry: {new Date(run.retry_at * 1000).toLocaleString()}
      </p>{/if}{#if run.next}<p>{run.next}</p>{/if}
    <details>
      <summary>Progress log</summary>{#each run.events ?? [] as event}<p class="text-sm my-2">
          {new Date(event.at * 1000).toLocaleTimeString()} · {event.message}
        </p>{/each}
      <p class="text-xs opacity-60">
        Full persistent logs remain available through process.sh logs.
      </p>
    </details>
  </section>{:else}<p>No recorded runs yet. New jobs publish their progress here.</p>{/each}
