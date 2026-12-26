<script lang="ts">
  import { canEdit } from '../lib/session';
  import IntelligentReview from './IntelligentReview.svelte';
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import { groupRuns, type ProcessingRun } from '../lib/processingRuns';
  import ProcessingRunCard from '../components/ProcessingRunCard.svelte';

  type StorageReport = {
    reserve: number;
    disk: { free: number; total: number; low: boolean; inodes: number | null } | null;
    backups: {
      count: number;
      size: number;
      eligible: number;
      eligible_bytes: number;
      enabled: boolean;
      updated_at: number;
      free: number;
    } | null;
  };

  function bytes(value: number) {
    if (value === 0) return '0 B';
    return value >= 2 ** 30
      ? (value / 2 ** 30).toFixed(1) + ' GiB'
      : (value / 2 ** 20).toFixed(1) + ' MiB';
  }

  let storage = $state<StorageReport>();
  let runs = $state<ProcessingRun[]>([]);
  let error = $state('');
  let loading = $state(true);
  let refreshing = $state(false);
  let lastRefresh = $state<Date | null>(null);
  let groups = $derived(groupRuns(runs));
  let disposed = false;
  let controller: AbortController | null = null;

  async function load() {
    if (refreshing || disposed) return;
    refreshing = true;
    controller = new AbortController();
    try {
      const response = await request<{ runs: ProcessingRun[]; storage?: StorageReport }>(
        '/api/processing-status',
        {
          signal: controller.signal,
        },
      );
      if (disposed) return;
      runs = response.runs;
      storage = response.storage;
      lastRefresh = new Date();
      error = '';
    } catch (e) {
      if (!disposed) error = errorMessage(e);
    } finally {
      if (!disposed) {
        loading = false;
        refreshing = false;
      }
    }
  }

  onMount(() => {
    void load();
    const timer = setInterval(() => {
      if (!document.hidden) void load();
    }, 10000);
    const visible = () => {
      if (!document.hidden) void load();
    };
    document.addEventListener('visibilitychange', visible);
    return () => {
      disposed = true;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', visible);
      controller?.abort();
    };
  });
</script>

<svelte:head><title>Processing | Ruslex</title></svelte:head>

<header class="flex flex-wrap items-start justify-between gap-3 mb-5">
  <div>
    <p class="kicker">Operations</p>
    <h2 class="text-3xl font-bold mt-2">Processing</h2>
    <p class="mt-2 text-sm opacity-70">
      Monitor AI jobs. Scanning, staging proposals and applying changes are separate steps.
    </p>
  </div>
  <div class="flex flex-col items-end gap-1">
    <button class="btn btn-outline btn-sm" onclick={load} disabled={refreshing}>
      {#if refreshing}<span class="loading loading-spinner loading-xs"></span>{/if}
      Refresh
    </button>
    <p class="text-xs opacity-60">
      {lastRefresh ? 'Updated ' + lastRefresh.toLocaleTimeString() : 'Auto-refresh every 10s'}
    </p>
  </div>
</header>
{#if $canEdit}<IntelligentReview />{/if}

{#if error}
  <div class="alert alert-error mb-4" role="alert">
    <span>{error}{lastRefresh ? ' Showing the last successfully loaded status.' : ''}</span>
  </div>
{/if}

{#if storage}
  {@const disk = storage.disk}
  {@const backups = storage.backups}
  <section class="surface p-4 mb-5" aria-label="Storage">
    <div class="grid gap-4 sm:grid-cols-2">
      <div>
        <p class="meta-label">Dictionary volume</p>
        {#if disk}
          <p class="font-semibold mt-1">{bytes(disk.free)} free of {bytes(disk.total)}</p>
          <progress
            class="progress w-full {disk.low ? 'progress-warning' : 'progress-primary'}"
            aria-label="Disk space used"
            value={disk.total - disk.free}
            max={disk.total || 1}
          ></progress>
          <p class="text-xs opacity-70">
            {bytes(storage.reserve)} safety reserve
            {#if disk.inodes !== null}
              · {disk.inodes.toLocaleString()} free inodes{/if}
          </p>
        {:else}
          <p>Free space unavailable</p>
        {/if}
      </div>
      <div>
        <div class="flex items-center gap-2 flex-wrap">
          <p class="meta-label">Backups</p>
          {#if backups}
            <span class="badge badge-sm badge-outline"
              >Auto-rotation {backups.enabled ? 'on' : 'off'}</span
            >
          {/if}
        </div>
        {#if backups}
          <p class="font-semibold mt-1">{backups.count} backups · {bytes(backups.size)}</p>
          <p class="text-sm">
            {backups.eligible} eligible for cleanup · {bytes(backups.eligible_bytes)}
          </p>
          <p class="text-xs opacity-70 mt-1">
            {bytes(backups.free)} free on backup volume as of {new Date(
              backups.updated_at * 1000,
            ).toLocaleString()}
          </p>
        {:else}
          <p class="text-sm mt-1">
            Run <code>./manage.sh storage refresh</code> on the server to load backup totals.
          </p>
        {/if}
      </div>
    </div>
    {#if disk?.low}
      <p class="alert alert-warning mt-3 text-sm" role="alert">
        Low disk space or inodes. Preview cleanup on the server with <code
          >./manage.sh storage plan</code
        >.
      </p>
    {/if}
  </section>
{/if}

{#if loading}
  <span class="loading loading-spinner" role="status" aria-label="Loading processing status"></span>
{:else if runs.length}
  <section class="grid grid-cols-2 sm:grid-cols-3 gap-3 mb-6" aria-label="Processing summary">
    <div class="surface p-4">
      <p class="meta-label">Running</p>
      <p class="text-2xl font-semibold mt-1">
        {groups.active.filter((run) => run.state === 'running').length}
      </p>
    </div>
    <div class="surface p-4">
      <p class="meta-label">Waiting for provider</p>
      <p class="text-2xl font-semibold mt-1">
        {groups.active.filter((run) => run.state === 'waiting').length}
      </p>
    </div>
    <div class="surface p-4 col-span-2 sm:col-span-1">
      <p class="meta-label">Other latest runs</p>
      <p class="text-2xl font-semibold mt-1">{groups.recent.length}</p>
    </div>
  </section>
  <section class="mb-6">
    <h3 class="font-bold text-lg mb-3">Active jobs</h3>
    {#if groups.active.length}
      <div class="grid gap-3 lg:grid-cols-2">
        {#each groups.active as run (run.id)}<ProcessingRunCard {run} />{/each}
      </div>
    {:else}
      <p class="surface p-4 text-sm opacity-70">No active jobs reported.</p>
    {/if}
  </section>
  {#if groups.recent.length}
    <section class="mb-6">
      <h3 class="font-bold text-lg mb-3">Latest runs by audit</h3>
      <div class="grid gap-3 lg:grid-cols-2">
        {#each groups.recent as run (run.id)}<ProcessingRunCard {run} />{/each}
      </div>
    </section>
  {/if}
  {#if groups.history.length}
    <details class="mb-6">
      <summary class="font-bold cursor-pointer mb-3">Earlier runs ({groups.history.length})</summary
      >
      <div class="grid gap-3 lg:grid-cols-2">
        {#each groups.history as run (run.id)}<ProcessingRunCard {run} />{/each}
      </div>
    </details>
  {/if}
{:else if !error}
  <div class="surface p-6">
    <h3 class="font-bold">No recorded runs yet</h3>
    <p class="text-sm mt-2 opacity-70">New processing jobs publish their progress here.</p>
  </div>
{/if}
