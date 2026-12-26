<script lang="ts">
  import { downloadReview, matchApprovals } from '../lib/reviewSelection';
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';

  let { initial, close }: { initial: string; close: () => void } = $props();
  type Audit = { name: string; category: string; model: string; count: number };
  type Proposal = {
    kind: string;
    verified?: boolean;
    existing?: { id: number; prefix: string; branch: string; usage_note: string };
    redundant?: boolean;
    meanings?: (string | null)[];
    reason: string;
    family?: string;
    parent?: number;
    parent_label?: string;
    prefix?: string;
    branch?: string;
    note?: string;
    description?: string;
    senses?: (number | null)[];
  };
  type Row = {
    key: string;
    vote_hash?: string;
    combined?: { id: number; key: string; note: string; reason: string; original: string }[];
    path?: {
      source: number;
      target: number;
      source_label: string;
      target_label: string;
      relations: number[];
      proposals: string[];
    }[];
    narrower?: (number | null)[][];
    audit: string;
    id: number;
    category: string;
    action: string;
    confidence: string;
    label: string;
    model: string;
    eligible: boolean;
    issue: string;
    words: { id: number; lemma: string }[];
    proposal: Proposal | null;
    reason: string;
  };
  type Preview = { ticket: string; rows: Row[] };
  type Receipt = {
    backup: string;
    applied: string[];
    consolidated?: string[];
    remaining: Record<string, number>;
  };
  const endpoint = '/api/review/ai-batch';
  const pageSize = 25;
  let audits = $state<Audit[]>([]);
  let names = $state<string[]>([]);
  let preview = $state<Preview | null>(null);
  let selection = $state<Preview | null>(null);
  let receipt = $state<Receipt | null>(null);
  let selected = $state<string[]>([]);
  let skipped = $state<string[]>([]);
  let importing = $state(false);
  async function importList(input: HTMLInputElement) {
    const file = input.files?.[0];
    if (!file || !preview || selection || busy) return;
    const source = preview;
    input.value = '';
    importing = true;
    skipped = [];
    error = '';
    selected = [];
    try {
      if (file.size > 512000) throw Error('The approval list is too large.');
      const result = matchApprovals(JSON.parse(await file.text()), source.rows);
      if (preview !== source || selection) return;
      selected = result.matched;
      skipped = result.skipped;
      resetView();
      status = 'selected';
    } catch (e) {
      error = errorMessage(e);
    } finally {
      importing = false;
    }
  }
  let confirmation = $state('');
  let busy = $state(true);
  let error = $state('');
  let query = $state('');
  let category = $state('');
  let action = $state('');
  let status = $state('');
  let page = $state(0);
  let groups = $derived([
    ...new Set(
      audits
        .map((a) => a.name.match(/^(.+)_(?:relationships|families|paronyms)_\d+$/)?.[1])
        .filter((v): v is string => !!v),
    ),
  ]);
  function groupNames(prefix: string) {
    return audits
      .filter((a) => a.name.match(/^(.+)_(?:relationships|families|paronyms)_\d+$/)?.[1] === prefix)
      .map((a) => a.name);
  }
  let rows = $derived((selection ?? preview)?.rows ?? []);
  const outcomes = $derived(
    new Map(selection?.rows.map((r) => [r.key, r.issue || 'Applied · ' + r.action])),
  );
  let ready = $derived(rows.filter((r) => !r.issue));
  function matchesStatus(r: Row) {
    switch (status) {
      case 'ready':
        return !r.issue;
      case 'held':
        return !!r.issue;
      case 'blocked':
        return r.eligible && !!r.issue;
      case 'cycle':
        return Boolean(r.path);
      case 'groups':
        return !!r.combined?.length;
      case 'memberships':
        return !!r.proposal?.existing;
      case 'scopes':
        return !!r.narrower;
      default:
        return selected.includes(r.key);
    }
  }
  let matches = $derived(
    rows.filter(
      (r) =>
        (!category || r.category === category) &&
        (!action || r.action === action) &&
        (!status || matchesStatus(r)) &&
        (!query.trim() ||
          [
            r.audit,
            r.id,
            r.label,
            r.reason,
            r.issue,
            r.proposal?.family,
            r.proposal?.reason,
            r.proposal?.kind,
          ]
            .join(' ')
            .toLowerCase()
            .includes(query.trim().toLowerCase())),
    ),
  );
  let selectable = $derived(matches.filter((r) => !r.issue));
  let current = $derived(matches.slice(page * pageSize, (page + 1) * pageSize));
  const extra = $derived(ready.reduce((n, r) => n + (r.combined?.length ?? 0), 0));
  let expected = $derived('APPLY ' + (ready.length + extra));
  function resetView() {
    query = category = action = status = confirmation = '';
    page = 0;
    error = '';
  }
  function chooseAudits() {
    preview = selection = receipt = null;
    skipped = [];
    selected = [];
    resetView();
  }
  onMount(async () => {
    try {
      audits = await request<Audit[]>(endpoint);
      if (initial) names = [initial];
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  });

  async function rehearse(subset = false) {
    if (busy) return;
    busy = true;
    error = '';
    try {
      const body = subset && preview ? { ticket: preview.ticket, keys: selected } : { names };
      const result = await mutate<Preview>(endpoint + '/preview', 'POST', body);
      if (subset) selection = result;
      else {
        preview = result;
        selected = [];
      }
      resetView();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }

  function download() {
    if (!preview) return;
    // Export the evidence and outcomes, never the signed application tickets.
    const report = {
      audits: names,
      decisions: preview.rows,
      reviewedSelection: selection?.rows,
      application: receipt,
    };
    downloadReview('ruslex-review', report);
  }

  const portable = $derived(
    rows.filter(
      (r) =>
        selected.includes(r.key) &&
        r.vote_hash &&
        !r.issue &&
        r.action === 'approve' &&
        !r.combined?.length &&
        !r.proposal?.redundant,
    ),
  );

  function downloadList() {
    downloadReview('ruslex-approvals', {
      format: 'ruslex-approvals-v1',
      approvals: portable.map(({ key, vote_hash }) => ({ key, vote_hash })),
    });
  }

  async function apply() {
    if (!selection || !ready.length || busy || confirmation !== expected) return;
    busy = true;
    error = '';
    try {
      receipt = await mutate<Receipt>(endpoint + '/apply', 'POST', {
        ticket: selection.ticket,
        confirmation,
      });
      resetView();
    } catch (e) {
      error = errorMessage(e);
      confirmation = '';
    } finally {
      busy = false;
    }
  }
</script>

{#snippet pager()}
  <div class="flex items-center justify-between gap-2 text-sm my-3">
    <button class="btn btn-sm btn-outline" disabled={!page} onclick={() => page--}
      >← Previous</button
    >
    <span
      >{matches.length ? page * pageSize + 1 : 0}–{page * pageSize + current.length} of {matches.length}</span
    >
    <button
      class="btn btn-sm btn-outline"
      disabled={(page + 1) * pageSize >= matches.length}
      onclick={() => page++}>Next →</button
    >
  </div>
{/snippet}

<div class="flex flex-wrap items-center gap-3 mb-4">
  {#if !preview}
    <button class="btn btn-sm btn-ghost" disabled={busy} onclick={close}>← Single audit</button>
  {:else}
    <button class="btn btn-sm btn-ghost" disabled={busy} onclick={chooseAudits}
      >← Choose audits</button
    >
  {/if}
  <h4 class="font-semibold">
    {receipt
      ? 'Application report'
      : selection
        ? 'Review selection'
        : preview
          ? 'Preflight results'
          : 'Saved audits'}
  </h4>
  {#if preview}
    <button class="btn btn-outline btn-sm" disabled={busy} onclick={download}
      >Download review JSON</button
    >
  {/if}
</div>

{#if busy}<p role="status" class="mb-4">
    <span class="loading loading-spinner loading-sm"></span>
    {selection
      ? 'Saving backup and decisions…'
      : names.length
        ? 'Checking a disposable copy…'
        : 'Loading saved audits…'}
  </p>{/if}
{#if error}<div role="alert" class="alert alert-error mb-3">{error}</div>{/if}
{#if !preview}
  <p class="text-sm mb-4">
    Choose completed audits. Preflight checks a temporary copy without changing your dictionary or
    calling a model.
  </p>
  <div class="flex flex-wrap gap-2 mb-3">
    {#each groups as prefix}
      <button
        class="btn btn-sm btn-outline"
        disabled={busy}
        onclick={() => (names = groupNames(prefix))}
        >Select {prefix} ({groupNames(prefix).length})</button
      >
    {/each}
    {#if names.length}<button
        class="btn btn-sm btn-ghost"
        disabled={busy}
        onclick={() => (names = [])}>Clear</button
      >{/if}
  </div>
  <div class="max-h-96 overflow-y-auto">
    {#each audits as audit (audit.name)}
      <label class="flex items-center gap-3 py-3 border-t border-base-300">
        <input
          type="checkbox"
          class="checkbox checkbox-sm"
          value={audit.name}
          bind:group={names}
          disabled={busy}
        />
        <span class="min-w-0 flex-1 break-all"
          ><strong>{audit.name}</strong><small class="block opacity-70"
            >{audit.category} · {audit.model}</small
          ></span
        >
        <span class="tabular-nums">{audit.count}</span>
      </label>
    {:else}
      {#if !busy && !error}<p>No completed relationship, paronym or family audits found.</p>{/if}
    {/each}
  </div>
  <div class="mt-4 flex gap-4 flex-wrap items-center">
    <button class="btn btn-primary" disabled={busy || !names.length} onclick={() => rehearse()}
      >Run preflight</button
    >
    <span
      >{names.length} audits · {audits
        .filter((a) => names.includes(a.name))
        .reduce((n, a) => n + a.count, 0)} decisions</span
    >
  </div>
{:else if receipt}
  <p role="status" class="alert alert-success">
    {receipt.applied.length} applied · {receipt.consolidated?.length ?? 0} consolidated · {rows.length -
      receipt.applied.length} skipped in selection · {preview.rows.length -
      rows.length -
      (receipt.consolidated?.length ?? 0)} outside selection
  </p>
  <p class="my-4 break-all">
    Lexicon backup · <code>lexicon/review-backups/{receipt.backup}</code>
  </p>
  <h5 class="font-semibold">Still pending or deferred across the reviewed queues</h5>
  {#each Object.entries(receipt.remaining) as [kind, count]}
    <p>{kind} · {count}</p>
  {/each}
  <details class="mt-4">
    <summary>Applied and skipped decisions</summary>
    {#each preview.rows as r}
      <div class="py-2 border-b border-base-300 break-words">
        {r.key} · {r.label} · {receipt.consolidated?.includes(r.key)
          ? 'Consolidated'
          : (outcomes.get(r.key) ?? (r.issue ? 'Held · ' + r.issue : 'Outside selection'))}
      </div>
    {/each}
  </details>
{:else}
  <p class="text-sm mb-4">
    No live changes. {selection
      ? 'Check these decisions before confirming.'
      : 'Only ready decisions can be selected. Rejections close proposals without correcting them.'}
  </p>
  <div class="grid gap-2 grid-cols-2 sm:grid-cols-4 mb-4">
    {#each [['Reviewed', rows.length], ['Originally eligible', rows.filter((r) => r.eligible).length], ['Ready', ready.length], ['Held', rows.length - ready.length]] as metric}
      <div class="rounded-lg bg-base-200 p-3">
        <p class="text-sm">{metric[0]}</p>
        <strong class="text-xl tabular-nums">{metric[1]}</strong>
      </div>
    {/each}
  </div>
  <details class="mb-4 text-sm">
    <summary>Reasons for holds ({rows.length - ready.length})</summary>
    {#each [...new Set(rows.map((r) => r.issue).filter(Boolean))] as reason}
      <p class="py-1">{rows.filter((r) => r.issue === reason).length} · {reason}</p>
    {/each}
  </details>
  <div class="flex flex-wrap gap-2 mb-3">
    {#each [['', 'All'], ['approve', 'Approvals'], ['reject', 'Rejections'], ['abstain', 'Abstentions']] as [key, title]}
      <button
        class="btn btn-sm {action === key ? 'btn-primary' : 'btn-outline'}"
        aria-pressed={action === key}
        onclick={() => {
          action = key;
          page = 0;
        }}>{title} ({rows.filter((r) => !key || r.action === key).length})</button
      >
    {/each}
  </div>
  <div class="flex flex-wrap gap-2 items-center mb-3">
    <select
      aria-label="Queue"
      class="select select-sm select-bordered"
      bind:value={category}
      onchange={() => (page = 0)}
    >
      <option value="">All queues</option>
      <option value="relationships">Relationships</option><option value="paronyms">Paronyms</option
      ><option value="families">Families</option>
    </select>
    <select
      aria-label="Preflight status"
      class="select select-sm select-bordered"
      bind:value={status}
      onchange={() => (page = 0)}
    >
      <option value="">All statuses</option><option value="ready">Ready</option><option value="held"
        >Held for review</option
      >
      <option value="blocked">Eligible but blocked</option>
      <option value="cycle">Derivation cycles</option>
      <option value="groups">Consolidated families</option>
      <option value="memberships">Existing memberships</option>
      <option value="scopes">Overlapping paronyms</option>
      {#if !selection}<option value="selected">Selected</option>{/if}
    </select>
    <input
      class="input input-sm input-bordered min-w-0 flex-1"
      aria-label="Search decisions"
      placeholder="Word, ID, audit or reason"
      bind:value={query}
      oninput={() => (page = 0)}
    />
    <button class="btn btn-sm btn-ghost" onclick={resetView}>Reset filters</button>
  </div>
  {#if !selection}
    <div class="my-3 text-sm space-y-2">
      <label class="flex flex-wrap gap-2 items-center font-medium"
        >Load approval list
        <input
          type="file"
          class="file-input file-input-sm max-w-full"
          accept=".json"
          disabled={busy || importing}
          onchange={(e) => importList(e.currentTarget)}
        />
      </label>
      <p>
        Replaces the current selection with matching, unchanged approvals. No decisions are saved.
      </p>
      {#if portable.length}
        <button class="btn btn-sm btn-outline" disabled={busy || importing} onclick={downloadList}>
          Download standalone approvals ({portable.length})
        </button>
      {/if}
      {#if skipped.length}<details>
          <summary>{skipped.length} unavailable, changed or held</summary>
          <p class="break-words">{skipped.join(' · ')}</p>
        </details>{/if}
    </div>
    <div class="flex gap-2 flex-wrap items-center">
      <button
        class="btn btn-outline btn-sm"
        disabled={busy || !selectable.length}
        onclick={() => {
          selected = [...new Set([...selected, ...selectable.map((r) => r.key)])];
        }}>Select all {selectable.length} matching ready</button
      >
      <button
        class="btn btn-sm btn-ghost"
        disabled={busy || !selected.length}
        onclick={() => {
          selected = [];
          page = 0;
        }}>Clear selection</button
      >
      <button
        class="btn btn-primary btn-sm"
        disabled={busy || !selected.length}
        onclick={() => rehearse(true)}>Review selection ({selected.length})</button
      >
    </div>
  {:else}
    <div class="border border-base-300 p-4 rounded-lg space-y-3">
      <strong>Entire selection across all filters</strong>
      {#if extra}<p>
          {extra} additional proposals will close with their matching family placements. All original
          explanations remain in review history.
        </p>{/if}
      <p>
        {ready.filter((r) => r.action === 'approve').length} approvals · {ready.filter(
          (r) => r.action === 'reject',
        ).length} rejections · {rows.length - ready.length} skipped
      </p>
      <button
        class="btn btn-sm btn-outline"
        disabled={busy}
        onclick={() => {
          selection = null;
          resetView();
        }}>Edit selection</button
      >
      {#if ready.length}
        <p class="text-sm">
          After reviewing, type <code>{expected}</code> to enable saving. This creates one lexicon backup
          and changes the live dictionary.
        </p>
        <div class="flex flex-wrap gap-2">
          <input
            class="input input-bordered input-sm"
            autocomplete="off"
            aria-label="Confirm reviewed decisions"
            disabled={busy}
            bind:value={confirmation}
          />
          <button
            class="btn btn-sm btn-primary"
            disabled={busy || confirmation !== expected}
            onclick={apply}>Back up and apply</button
          >
        </div>
      {/if}
    </div>
  {/if}
  {@render pager()}
  {#each current as row (row.key)}
    {@const p = row.proposal}
    <article class="border-t border-base-300 py-4 break-words">
      <div class="flex gap-2 items-center flex-wrap">
        {#if !selection && !row.issue}
          <input
            class="checkbox checkbox-sm"
            type="checkbox"
            aria-label={'Select ' + row.key}
            value={row.key}
            disabled={busy}
            checked={selected.includes(row.key)}
            onchange={(event) => {
              selected = event.currentTarget.checked
                ? [...selected, row.key]
                : selected.filter((key) => key !== row.key);
              if (status === 'selected' && page && !current.length) page--;
            }}
          />
        {/if}
        <strong class="text-lg russian" lang="ru">{row.label}</strong>
        <span class="badge badge-outline">{row.action} · {row.confidence}</span>
        {#if !row.issue}<span class="badge badge-success">Ready</span>{/if}
      </div>
      <p class="text-xs mt-1 opacity-70 break-all">{row.audit} · #{row.id} · {row.model}</p>
      {#if row.issue}<p class="font-medium text-sm mt-2">Held · {row.issue}</p>{/if}
      {#if row.path}
        <div class="my-2 p-3 text-sm rounded-lg bg-base-200">
          <strong>Reverse path that would close the cycle</strong>
          {#each row.path as step}
            <p>
              <a class="link" target="_blank" rel="noopener" href={'/word/' + step.source}
                >{step.source_label} #{step.source}</a
              >
              →
              <a class="link" target="_blank" rel="noopener" href={'/word/' + step.target}
                >{step.target_label} #{step.target}</a
              >
              ·
              {step.relations.length
                ? 'Stored link #' + step.relations.join(', #')
                : 'Proposed by ' + step.proposals.join(', ')}
            </p>
          {/each}
        </div>
      {/if}
      {#if row.narrower}<p class="text-sm">
          Narrower sense mappings · {row.narrower
            .map((x) => x.map((s) => s ?? 'all').join(' → '))
            .join(' · ')}
        </p>{/if}
      {#if p?.existing}<div class="text-sm mt-2">
          <strong
            >{p.redundant
              ? 'Confirm existing placement without changing it'
              : 'Existing membership'} #{p.existing.id}</strong
          >
          <p>
            Prefix {p.existing.prefix || '—'} · Branch {p.existing.branch || '—'} · {p.existing
              .usage_note || 'No usage note'}
          </p>
        </div>{/if}
      {#if row.combined?.length}
        <div class="p-3 mt-3 rounded-lg bg-base-200 text-sm">
          <strong>Same placement · {row.combined.length + 1} proposals</strong>
          <p>
            Approval uses the note below and records the matching proposals together. Other notes
            remain in history. Undo from #{row.id} restores the group.
          </p>
          {#each row.combined as peer}
            <details>
              <summary>{peer.key} · {peer.note || 'No other note'}</summary>
              <p>{peer.original}</p>
              <p>{peer.reason}</p>
            </details>
          {/each}
        </div>
      {/if}
      <div class="mt-3 grid gap-3 md:grid-cols-2 text-sm">
        <div class="bg-base-200 rounded-lg p-3 space-y-1">
          <h5 class="font-semibold">
            {p?.verified ? 'Original proposal' : 'Current queue record'}
          </h5>
          {#if p}
            {#if p.kind === 'family'}
              <p>
                Family · {p.family ?? 'Unassigned'} · Branch · {p.branch || '—'} · Prefix · {p.prefix ||
                  '—'}
              </p>
              {#if p.parent}<p>
                  Parent · <a class="link" target="_blank" rel="noopener" href={'/word/' + p.parent}
                    >{p.parent_label || p.parent}</a
                  >
                </p>{/if}
              {#if p.description}<p>{p.description}</p>{/if}
              {#if p.note}<p>{p.note}</p>{/if}
            {:else}
              <p>{p.kind} · Senses {p.senses?.map((s) => s ?? 'all').join(' → ')}</p>
              {#each p.meanings ?? [] as meaning, index}
                {#if meaning}<p>{row.words[index]?.lemma} · {meaning}</p>{/if}
              {/each}
            {/if}
            <p>{p.reason}</p>
          {:else}<p>Proposal unavailable</p>{/if}
        </div>
        <div class="p-3 space-y-1">
          <h5 class="font-semibold">Second opinion</h5>
          <p>{row.reason}</p>
        </div>
      </div>
      <div class="mt-2 flex flex-wrap gap-3">
        {#each row.words ?? [] as word}
          <a
            class="link link-primary text-sm"
            href={'/word/' + word.id}
            target="_blank"
            rel="noopener">{word.lemma} ↗</a
          >
        {/each}
      </div>
    </article>
  {/each}
  {#if matches.length > pageSize}{@render pager()}{/if}
{/if}
