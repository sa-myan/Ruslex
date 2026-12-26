<script lang="ts">
  import {
    dateLabel,
    isActive,
    runProgress,
    runState,
    stageLabel,
    type ProcessingRun,
  } from '../lib/processingRuns';

  let { run }: { run: ProcessingRun } = $props();
  let status = $derived(runState(run.state));
  let progress = $derived(runProgress(run));
  let requested = $derived(run.requested_model ?? run.model);
  let activeModel = $derived(run.active_model ?? requested);
</script>

<article class="surface p-4 sm:p-5 space-y-4 min-w-0">
  <header class="flex flex-wrap items-start justify-between gap-2">
    <div class="min-w-0">
      <h3 class="font-bold">{run.task}</h3>
      {#if run.workspace}
        <p class="text-sm opacity-70 break-all">{run.workspace}</p>
      {/if}
    </div>
    <span class="badge {status.tone} whitespace-nowrap">{status.label}</span>
  </header>

  <div class="space-y-2">
    {#if run.stage}<p class="text-sm font-semibold capitalize">{stageLabel(run.stage)}</p>{/if}
    {#if progress}
      <div class="flex flex-wrap items-baseline justify-between gap-1">
        <p class="text-sm tabular-nums">
          <strong>{progress.completed.toLocaleString()}</strong> / {progress.total.toLocaleString()}
          saved
        </p>
        <span class="font-semibold tabular-nums">{progress.percent}%</span>
      </div>
      <progress
        class="progress {run.state === 'completed'
          ? 'progress-success'
          : 'progress-primary'} w-full"
        aria-label="Saved items in this stage"
        value={progress.percent}
        max={100}
      ></progress>
      <p class="text-xs opacity-70">
        {progress.remaining.toLocaleString()} remaining in this stage
      </p>
    {:else if isActive(run)}
      <progress class="progress progress-primary w-full" aria-label="Preparing processing stage"
      ></progress>
      <p class="text-sm opacity-70">Preparing or processing · no item count reported yet.</p>
    {/if}
  </div>

  <dl class="grid sm:grid-cols-2 gap-x-4 gap-y-2 text-sm">
    <div>
      <dt class="meta-label">Last update</dt>
      <dd>{dateLabel(run.updated_at)}</dd>
    </div>
    {#if activeModel}
      <div class="min-w-0">
        <dt class="meta-label">{isActive(run) ? 'Latest request model' : 'Last model'}</dt>
        <dd class="break-all">{activeModel}</dd>
        {#if requested && activeModel !== requested}
          <dd class="text-xs opacity-70 break-all">Requested: {requested}</dd>
        {/if}
      </div>
    {/if}
    {#if run.state === 'waiting' && run.retry_at}
      <div>
        <dt class="meta-label">Next automatic retry</dt>
        <dd>{dateLabel(run.retry_at)}</dd>
      </div>
    {/if}
  </dl>
  {#if run.next}
    <p class="rounded-lg bg-base-200 px-3 py-2 text-sm">{run.next}</p>
  {/if}
  <details class="border-t border-base-300 pt-3">
    <summary class="font-semibold text-sm cursor-pointer">
      Recent activity {#if run.events?.length}({run.events.length}){/if}
    </summary>
    <ol class="mt-2 max-h-64 overflow-y-auto space-y-2 text-sm">
      {#each [...(run.events ?? [])].reverse() as event}
        <li class="grid grid-cols-[auto_1fr] gap-3">
          <time class="opacity-60 tabular-nums whitespace-nowrap"
            >{new Date(event.at * 1000).toLocaleTimeString()}</time
          >
          <span class="break-words min-w-0">{event.message}</span>
        </li>
      {:else}
        <li class="opacity-70">No recent activity recorded.</li>
      {/each}
    </ol>
    <p class="text-xs opacity-70 mt-3">Full persistent logs: <code>./process.sh logs</code>.</p>
  </details>
</article>
