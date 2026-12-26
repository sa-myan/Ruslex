<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import ReviewCorrections from './ReviewCorrections.svelte';
  import ReviewPlan from './ReviewPlan.svelte';
  import type { Job, Index } from '../lib/intelligent';
  const url = '/api/intelligent-review';
  let jobs = $state<Job[]>([]),
    job = $state<Job | null>(null),
    online = $state(false),
    busy = $state(false),
    error = $state('');
  let model = $state('openai/gpt-6.3-astra'),
    bookModel = $state('openai/gpt-6.2-sol'),
    verify = $state(''),
    workers = $state(2);
  let escalate = $state(false),
    all = $state(false),
    mode = $state<'review' | 'book' | 'sources'>('review');
  let confirmation = $state(''),
    active = $state(''),
    polling = false,
    disposed = false;
  let version = 0;
  async function refresh(id = active, force = false) {
    if ((polling && !force) || disposed) return;
    const n = ++version;
    polling = true;
    try {
      const index = await request<Index>(url);
      if (n !== version || disposed) return;
      jobs = index.jobs;
      online = index.online;
      const head = jobs.find((j) => j.id === id);
      if (head && (force || job?.updated !== head.updated || head.status === 'running')) {
        const next = await request<Job>(url + '/' + id + '?report=1');
        if (n !== version || disposed) return;
        if (job?.revision !== next.revision || job?.status !== next.status) confirmation = '';
        if (job?.id !== next.id) model = next.config.model;
        job = next;
      }
    } catch (e) {
      if (n === version) error = errorMessage(e);
    } finally {
      if (n === version) polling = false;
    }
  }
  onMount(() => {
    void refresh();
    const interval = setInterval(() => {
      if (!busy) void refresh();
    }, 6000);
    return () => {
      disposed = true;
      clearInterval(interval);
    };
  });
  function show(id: string) {
    active = id;
    job = null;
    confirmation = '';
    error = '';
    mode = 'review';
    void refresh(id, true);
  }
  async function send(payload: Record<string, unknown> | FormData, start = false) {
    if (busy) return;
    error = '';
    busy = true;
    try {
      const next =
        payload instanceof FormData
          ? await request<Job>(url, { method: 'POST', body: payload })
          : await mutate<Job>(start ? url : url + '/' + active, 'POST', payload);
      if (start) model = next.config.model;
      active = next.id;
      job = next;
      confirmation = '';
      mode = 'review';
      await refresh(next.id, true);
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  function start(form: HTMLFormElement) {
    const base = { action: 'start', model, workers, escalate, all_queues: all };
    if (mode === 'book') {
      const data = new FormData(form);
      for (const [key, value] of Object.entries(base)) data.set(key, String(value));
      void send(data, true);
    } else void send(base, true);
  }
  function approve() {
    if (job && job.confirmation === confirmation)
      void send({ action: 'approve', revision: job.revision, confirmation });
  }
  const phase: Record<string, string> = {
    stage: 'Reading and enriching the book',
    rehearse: 'Testing promotion on a copy',
    publish: 'Import and aftercare',
    prepare: 'Checking saved reviews',
    infer: 'Independent AI review',
    plan: 'Selection rehearsal',
    commit: 'Backup and integrity checks',
    saved: 'Changes saved',
  };
</script>

<section class="surface p-4 sm:p-5 mb-6" aria-label="Intelligent review">
  <div class="flex items-center flex-wrap gap-3 mb-3">
    <h3 class="text-xl font-semibold">Intelligent review</h3>
    <span class="badge" class:badge-success={online}
      >{online ? 'Runner online' : 'Runner offline'}</span
    >
    <button class="btn btn-ghost btn-sm ml-auto" disabled={busy} onclick={() => show('')}
      >New run</button
    >
  </div>
  {#if !online}<p class="text-sm mb-3">
      Requests will stay queued until the server runner starts.
    </p>{/if}
  {#if jobs.length}
    <select
      aria-label="Saved runs"
      class="select select-bordered w-full mb-4"
      value={active}
      disabled={busy}
      onchange={(e) => show(e.currentTarget.value)}
    >
      <option value="">New review or import</option>
      {#each jobs as entry}
        <option value={entry.id}
          >{entry.config.title || 'Inbox'} · {entry.status.replaceAll('_', ' ')} · {new Date(
            entry.created * 1000,
          ).toLocaleString()} · {entry.id.slice(0, 6)}</option
        >
      {/each}
    </select>
  {/if}
  {#if error}<p class="alert alert-error my-3" role="alert">{error}</p>{/if}
  {#if mode === 'sources'}
    <ReviewCorrections
      close={() => {
        mode = 'review';
        if (active) void refresh(active, true);
      }}
    />
  {:else if !active}
    <div class="flex flex-wrap gap-2 mb-4">
      <button
        class="btn btn-sm"
        class:btn-primary={mode === 'review'}
        onclick={() => (mode = 'review')}>Review inbox</button
      >
      <button class="btn btn-sm" class:btn-primary={mode === 'book'} onclick={() => (mode = 'book')}
        >Import book</button
      >
      <button class="btn btn-outline btn-sm" onclick={() => (mode = 'sources')}
        >Source corrections</button
      >
    </div>
    <form
      onsubmit={(e) => {
        e.preventDefault();
        start(e.currentTarget);
      }}
    >
      <fieldset disabled={busy} class="space-y-3">
        {#if mode === 'book'}
          <p class="text-sm">
            Upload Mistral OCR. Import processing uses your model. You will see the proposed
            additions and page numbering before promotion.
          </p>
          <div class="grid sm:grid-cols-2 gap-3">
            <label
              >OCR file<input
                class="file-input w-full"
                type="file"
                name="file"
                accept=".zip,.json,.md"
                required
              /></label
            >
            <label>Title<input class="input w-full" name="title" required maxlength="180" /></label>
            <label>Edition<input class="input w-full" name="edition" maxlength="120" /></label>
            <label
              >Import model<input
                class="input w-full"
                name="book_model"
                bind:value={bookModel}
                required
              /></label
            >
            <label
              >Optional verification model<input
                class="input w-full"
                name="verify_model"
                bind:value={verify}
              /></label
            >
          </div>
          <details>
            <summary>Page range and numbering</summary>
            <div class="grid grid-cols-2 gap-3 my-2">
              <label
                >First PDF page<input
                  class="input w-full"
                  type="number"
                  min="1"
                  name="first"
                  placeholder="Automatic"
                /></label
              >
              <label
                >Last PDF page<input
                  class="input w-full"
                  type="number"
                  min="1"
                  name="last"
                  placeholder="Automatic"
                /></label
              >
              <label
                >OCR to PDF shift<input
                  class="input w-full"
                  type="number"
                  name="shift"
                  value="0"
                /></label
              >
              <label
                >Printed page offset<input
                  class="input w-full"
                  type="number"
                  name="offset"
                  value="0"
                /></label
              >
            </div>
          </details>
        {/if}
        <p class="text-sm">
          Reuses saved family, paronym and relationship reviews. Rehearses on a temporary copy. No
          changes are saved without confirmation.
        </p>
        <label class="flex gap-2 items-center"
          ><input type="checkbox" class="checkbox checkbox-sm" bind:checked={all} /> Include vocabulary,
          meanings, stress, OCR and constructions</label
        >
        <label class="flex gap-2 items-center"
          ><input type="checkbox" class="checkbox checkbox-sm" bind:checked={escalate} /> Ask a model
          about unresolved items across the chosen queues</label
        >
        {#if escalate}
          <label class="block"
            >Review model<input class="input w-full" required bind:value={model} /></label
          >
          <p class="text-sm">
            This can use paid requests and sends relevant dictionary and textbook excerpts to your
            configured provider. Saved matching answers are reused.
          </p>
        {/if}
        {#if escalate || mode === 'book'}
          <label class="block"
            >Parallel requests <select class="select select-sm" bind:value={workers}
              >{#each [1, 2, 3] as n}<option value={n}>{n}</option>{/each}</select
            ></label
          >
        {/if}
        <button class="btn btn-primary" type="submit"
          >{mode === 'book' ? 'Prepare book import' : 'Run intelligent review'}</button
        >
        {#if !escalate && mode === 'review'}<span class="text-sm ml-2">No new AI calls</span>{/if}
      </fieldset>
    </form>
  {:else if job}
    <h4 class="font-semibold">{job.config.title || 'Inbox'} · {job.status.replaceAll('_', ' ')}</h4>
    {#if job.error}<p role="alert" class="alert alert-warning my-3">{job.error}</p>{/if}
    {#if ['queued', 'running'].includes(job.status)}
      <p class="my-3" role="status">{phase[job.phase]} · You can leave this page.</p>
      {#if job.progress}<progress
          class="progress progress-primary w-full"
          value={job.progress.completed}
          max={job.progress.total}
        ></progress>
        <p>{job.progress.completed} / {job.progress.total} · {job.progress.reused} cached</p>{/if}
    {:else if job.status === 'failed'}
      <button
        class="btn btn-outline btn-sm"
        disabled={busy}
        onclick={() =>
          send({ action: job?.phase === 'commit' || job?.phase === 'plan' ? 'rebuild' : 'resume' })}
        >{['commit', 'plan'].includes(job.phase)
          ? 'Rebuild review'
          : 'Resume from checkpoints'}</button
      >
    {:else if job.book && ['import_review', 'import_paused'].includes(job.status)}
      <p class="my-3">
        Append-only promotion rehearsal passed · {job.book.pages} pages · {job.book.total_new_rows} new
        rows · {job.book.uncertain_form_reviews} OCR exceptions
      </p>
      {#each job.book.sample as p}<blockquote class="rounded-lg bg-base-200 my-2 p-3">
          <b>PDF {p.pdf_page} · printed {p.printed_page ?? '—'}</b>
          <p class="break-words">{p.excerpt}</p>
        </blockquote>{/each}
      <details>
        <summary>Rows by table</summary>{#each Object.entries(job.book.new_rows) as [name, n]}<p>
            {name} · {n}
          </p>{/each}
      </details>
      <p class="my-3">
        {job.status === 'import_paused'
          ? 'Some import stages may already be saved. Resume the same workspace.'
          : 'Confirm to back up and promote this book.'} This runs book aftercare, including AI and automatic
        validated additions, then prepares a separate inbox review.
      </p>
      <label
        >Type <code>{job.confirmation}</code><input
          class="input input-bordered w-full my-2"
          autocomplete="off"
          bind:value={confirmation}
        /></label
      >
      <button
        class="btn btn-primary"
        disabled={busy || confirmation !== job.confirmation}
        onclick={approve}
        >{job.status === 'import_paused' ? 'Resume import' : 'Approve import'}</button
      >
    {:else if job.report}
      {#if job.promoted}<p class="alert alert-success my-3">
          Book promotion and aftercare completed.
        </p>{/if}
      {#if job.status === 'complete'}<p class="alert alert-success my-3">
          {job.applied} decisions saved. Backup · {job.backup}
        </p>{/if}
      {#if job.status === 'review' && job.remaining}
        <details class="my-3">
          <summary>Get another opinion on {job.remaining} unresolved items</summary>
          <p class="text-sm my-2">
            Starts a separate run using the same queues. This can send dictionary and textbook
            excerpts to your provider and incur charges. The count can change if evidence or the
            chosen model changes.
          </p>
          <label
            >Review model<input
              class="input input-bordered w-full my-2"
              bind:value={model}
              required
            /></label
          >
          <button
            class="btn btn-outline btn-sm"
            disabled={busy || !model}
            onclick={() =>
              send(
                {
                  action: 'start',
                  model,
                  workers,
                  escalate: true,
                  all_queues: job!.config.categories.length > 3,
                },
                true,
              )}>Start paid review</button
          >
        </details>
      {/if}
      {#key job.id + job.revision}
        <ReviewPlan {job} {busy} {send} sources={() => (mode = 'sources')} />
      {/key}
    {/if}
  {:else}
    <p>Loading saved review…</p>
  {/if}
</section>
