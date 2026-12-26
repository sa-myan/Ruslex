<script lang="ts">
  import type { Job, Row } from '../lib/intelligent';
  import { evidenceHref } from '../lib/evidence';
  let {
    job,
    busy,
    send,
    sources,
  }: {
    job: Job;
    busy: boolean;
    send: (v: Record<string, unknown>) => Promise<void>;
    sources: () => void;
  } = $props();
  const report = $derived(job.report!);
  let selected = $state<string[]>([]);
  let edits = $state<Record<string, string>>({});
  let initialized = $state(false);
  $effect(() => {
    if (!initialized) {
      selected = [...report.selected];
      if (!job.summary.ready) tier = job.summary.uncertain ? 'uncertain' : 'human';
      initialized = true;
    }
  });
  let confirmation = $state(''),
    tier = $state('ready'),
    page = $state(0),
    search = $state(''),
    category = $state('');
  let complete = $derived(job.status === 'complete');
  const filters = [
    ['ready', 'Ready'],
    ['uncertain', 'Uncertain'],
    ['human', 'Human review'],
    ['grouped', 'Grouped'],
    ['selected', 'Selected'],
    ['', 'All'],
  ];
  let chosen = $derived(new Set(selected));
  let changed = $derived(
    selected.length !== report.selected.length || report.selected.some((key) => !chosen.has(key)),
  );
  let filtered = $derived(
    report.rows.filter(
      (r) =>
        (!tier || (tier === 'selected' ? chosen.has(r.key) : r.tier === tier)) &&
        (!category || r.category === category) &&
        (!search.trim() ||
          [r.label, r.key, r.source, r.operation, r.issue, r.proposal?.family, r.reason, r.effect]
            .join(' ')
            .toLowerCase()
            .includes(search.trim().toLowerCase())),
    ),
  );
  let pages = $derived(Math.max(1, Math.ceil(filtered.length / 16)));
  let position = $derived(Math.min(page, pages - 1));
  const words = (row: Row) =>
    row.evidence.words ?? [row.evidence.word, row.evidence.parent].filter((w) => !!w);
  function change(key: string, on: boolean) {
    if (!on) delete edits[key];
    selected = on ? [...new Set([...selected, key])] : selected.filter((k) => k !== key);
    confirmation = '';
  }
</script>

<p class="my-3">
  {job.summary.total} checked · {job.summary.reused} matching saved votes · {job.summary.ready} ready
  · {job.summary.uncertain} uncertain · {job.summary.human} need review · {job.summary.grouped} grouped
</p>
{#if !complete}
  <div class="p-3 rounded-lg bg-base-200 my-4 space-y-3">
    <p class="font-semibold">
      {selected.length} selected{#if !changed}
        · {job.count} decisions rehearsed{/if}
    </p>
    <div class="flex gap-2 flex-wrap">
      <button
        class="btn btn-outline btn-sm"
        disabled={busy}
        onclick={() => {
          edits = {};
          selected = report.rows
            .filter((r) => r.tier === 'ready' && r.selectable)
            .map((r) => r.key);
          confirmation = '';
        }}>Select ready</button
      >
      <button
        class="btn btn-ghost btn-sm"
        disabled={busy}
        onclick={() => {
          edits = {};
          selected = [];
          confirmation = '';
        }}>Clear</button
      >
      <button
        class="btn btn-ghost btn-sm"
        disabled={busy}
        onclick={() => send({ action: 'rebuild' })}>Recheck evidence</button
      >
    </div>
    {#if changed}
      <button
        class="btn btn-primary btn-sm"
        disabled={!selected.length || busy}
        onclick={() => send({ action: 'select', keys: selected, edits, revision: job.revision })}
        >Rehearse selection</button
      >
    {:else if job.count}
      <details>
        <summary class="font-semibold cursor-pointer">Inspect and approve changes</summary>
        <p class="mt-3">
          This saves the entire rehearsed selection across all filters. A verified backup is created
          before writing.
        </p>
        {#each [...new Set(report.rows
              .filter((r) => chosen.has(r.key))
              .map((r) => r.operation))] as op}
          <p>{op} · {report.rows.filter((r) => chosen.has(r.key) && r.operation === op).length}</p>
        {/each}
        <label class="block my-3"
          >Type <code>{job.confirmation}</code> after review
          <input
            class="input input-bordered"
            aria-label="Confirm review"
            autocomplete="off"
            bind:value={confirmation}
            disabled={busy}
          /></label
        >
        <button
          class="btn btn-primary btn-sm"
          disabled={busy || confirmation !== job.confirmation}
          onclick={() => send({ action: 'approve', confirmation, revision: job.revision })}
          >Back up and apply</button
        >
      </details>
    {/if}
  </div>
{/if}
{#if report.corrections.length}
  <details class="mb-4">
    <summary>Source checks ({report.corrections.length})</summary>
    {#each report.corrections as entry}<p class="py-1">
        {entry.old} → {entry.new} · {entry.issue || 'Separate confirmation'}
      </p>{/each}
    <button class="btn btn-sm btn-outline" onclick={sources}>Inspect original pages</button>
  </details>
{/if}
<div class="flex flex-wrap gap-2 my-3">
  {#each filters as [id, name]}
    <button
      class="btn btn-sm"
      class:btn-primary={tier === id}
      onclick={() => {
        tier = id;
        page = 0;
      }}>{name}</button
    >
  {/each}
</div>
<div class="flex flex-wrap gap-2 mb-3">
  <input
    class="input input-bordered flex-1 min-w-0"
    aria-label="Search reviews"
    placeholder="Word, ID or action"
    bind:value={search}
    oninput={() => (page = 0)}
  />
  <select
    aria-label="Queue"
    class="select select-bordered"
    bind:value={category}
    onchange={() => (page = 0)}
    ><option value="">All queues</option>
    {#each [...new Set(report.rows.map((r) => r.category))] as c}<option value={c}>{c}</option
      >{/each}</select
  >
</div>
{#snippet pager()}
  <div class="flex items-center justify-between gap-2 my-2 text-sm">
    <button class="btn btn-sm" disabled={!position} onclick={() => (page = position - 1)}
      >Previous</button
    >
    <span>{filtered.length} matches · {position + 1} / {pages}</span><button
      class="btn btn-sm"
      disabled={position + 1 >= pages}
      onclick={() => (page = position + 1)}>Next</button
    >
  </div>
{/snippet}
{@render pager()}
{#each filtered.slice(position * 16, position * 16 + 16) as r (r.key)}
  <article class="border-t border-base-300 py-4 break-words">
    <div class="flex items-center gap-2 flex-wrap">
      {#if !complete && r.selectable}<input
          type="checkbox"
          aria-label={'Select ' + r.key}
          checked={chosen.has(r.key)}
          onchange={(e) => change(r.key, e.currentTarget.checked)}
          class="checkbox checkbox-sm"
          disabled={busy}
        />{/if}
      {#if !complete && r.manual?.length}
        <select
          aria-label={'Decision for ' + r.key}
          class="select select-bordered select-sm"
          disabled={busy}
          value={edits[r.key] || ''}
          onchange={(e) => {
            const action = e.currentTarget.value;
            edits[r.key] = action;
            change(r.key, !!action);
          }}
        >
          <option value="">Leave pending</option>
          {#each r.manual as action}<option value={action}>{action}</option>{/each}
        </select>
      {/if}
      <strong lang="ru" class="text-lg">{r.label}</strong><span class="badge badge-outline"
        >{r.operation}</span
      >
      <span class="text-xs">{r.key} · {r.tier}</span>
    </div>
    {#if r.proposal?.family}<p>
        Family {r.proposal.family} · {r.proposal.prefix || '—'} · {r.proposal.branch ||
          'general'}{#if r.proposal.parent_label}
          · {r.proposal.parent_label} → {r.label}{/if}
      </p>
    {:else if r.proposal?.kind}<p>
        {r.proposal.kind} · {r.proposal.meanings?.map((m) => m ?? 'all meanings').join(' / ')}
      </p>{/if}
    {#if r.issue}<p class="text-sm font-semibold my-1">{r.issue}</p>{/if}
    {#if r.effect}<p class="alert my-2">{r.effect}</p>{/if}
    {#each r.path ?? [] as step}<p>
        {step.source_label} → {step.target_label} · {step.relations.length
          ? 'Stored #' + step.relations.join(', #')
          : step.proposals.join(', ')}
      </p>{/each}
    {#if r.proposal?.note}<p>{r.proposal.note}</p>{/if}
    {#if r.proposal?.existing}<p>
        Existing · {r.proposal.existing.prefix}
        {r.proposal.existing.branch}
        {r.proposal.existing.usage_note}
      </p>{/if}
    {#if r.proposal?.reason}<p class="my-2">{r.proposal.reason}</p>{/if}
    {#if r.option}<p>{JSON.stringify(r.option)}</p>{/if}
    {#each r.combined ?? [] as other}<p>
        Also closes {other.key} · {other.note} · {other.reason}
      </p>{/each}
    <p class="text-sm my-2">{r.source ?? r.model} · {r.reason}</p>
    {#if r.advice}<p class="text-sm font-semibold">
        {r.advice.model} · {r.advice.answer.action} · {r.advice.answer.confidence} · {r.advice
          .answer.reason}
      </p>{/if}
    <details class="text-sm mt-2">
      <summary class="cursor-pointer">Evidence and decision history</summary>
      {#each r.previous as v}<p>{v.audit} · {v.model} · {v.action} · {v.reason}</p>{/each}
      {#each words(r) as w}
        {#if w}
          <a href={'/word/' + w.id} target="_blank" rel="noopener" class="link font-semibold"
            >{w.lemma} ↗</a
          >
          {#each w.senses ?? [] as sense}<p>#{sense.id} · {sense.meaning}</p>{/each}
          {#each w.sources ?? [] as p}<blockquote class="my-2 bg-base-200 p-2">
              <a
                class="link"
                target="_blank"
                rel="noopener"
                href={evidenceHref(p.page_id, w.id, p.surface)}>{p.title} · PDF {p.pdf_page}</a
              >
              <p>{p.context}</p>
            </blockquote>{/each}
          {#each w.references ?? [] as p}<a
              class="link mr-3"
              target="_blank"
              rel="noopener"
              href={evidenceHref(p.id, w.id, p.surface)}>{p.title} · PDF {p.pdf_page}</a
            >{/each}
          {#each r.advice?.references?.[w.lemma] ?? [] as v}<p>
              OpenRussian · {v.reading} · {v.pos}
            </p>{/each}
        {/if}
      {/each}
      {#each r.evidence.sources ?? [] as p}<p>{p.title} · PDF {p.pdf_page} · {p.context}</p>{/each}
      <details>
        <summary>Full review evidence</summary>
        <pre class="whitespace-pre-wrap text-xs">{JSON.stringify(r.evidence, null, 2)}</pre>
      </details>
    </details>
  </article>
{:else}<p>No matching items in this view.</p>{/each}
{#if pages > 1}{@render pager()}{/if}
