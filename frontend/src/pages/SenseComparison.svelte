<script lang="ts">
  import LearnerReading from '../components/LearnerReading.svelte';
  import { onMount } from 'svelte';
  import { request } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import type { LearnerGroup } from '../lib/types';
  type Draft = {
    reason: string;
    confidence: string;
    stress: string;
    aspect: string;
    senses: {
      meaning: string;
      description: string;
      patterns: string[];
      tags: Record<string, string[]>;
      examples: { russian: string; english: string }[];
      evidence: { book: number; pdf: number; page: number; printed: number };
    }[];
  };
  const labels: Record<string, string> = {
    A: 'A · Current',
    B: 'B · Revised',
    C: 'C · Fresh',
    hold: 'Held',
    review: 'Uncertain',
    tie: 'Tie',
  };
  type Card = {
    completion?: { action: 'create' | 'extend'; components: number[]; words: string[]; pages: number[] };
    display_lemma?: string;
    entry_type?: string;
    reading_type?: string;
    fresh?: Draft;
    reading?: LearnerGroup[];
    selection?: string;
    judgment?: { prefer: string; reason: string; confidence: string; issues: string[] };
    problem?: string;
    revision_hold?: string;
    passages?: number;
    established?: number;
    added?: number;
    new_passages?: number;
    partial?: boolean;
    verified_windows?: number;
    unresolved?: { first: number; size: number; reason: string }[];
    editorial?: {
      links: {
        kind: string;
        target: string;
        reason: string;
        sense: number;
        state: string;
        previous: string[];
        target_id: number | null;
      }[];
      history: { ref: string; status: string }[];
      checks: string[];
      families: string[][];
      readings: string[];
      aspect: string | null;
    };
    id: number;
    lemma: string;
    pos: string;
    source: string;
    before: {
      id: number;
      meaning: string;
      description: string;
      example?: [string, string] | null;
      patterns: string[];
      readings: string[];
      curated: boolean;
    }[];
    groups: LearnerGroup[];
    action: string;
    confidence: string;
    hold: string;
    reason: string;
    verified?: { accept: boolean; reason: string };
    saved_model?: string;
    links: number;
    examples: number;
  };
  type Preview = {
    available: boolean;
    mode: string;
    revision: string;
    active?: string;
    has_full: boolean;
    previous?: boolean;
    has_previous?: boolean;
    compared?: number;
    preferences?: Record<string, number>;
    strategy?: string;
    added_senses?: number;
    added_uses?: number;
    reference_uses?: number;
    unchanged?: number;
    new_windows?: number;
    verified_windows?: number;
    partial_cards?: number;
    partial_comparisons?: number;
    expression_completion?: {
      created: number;
      updated: number;
      links: number;
      references: number;
      held: number;
      issues: [string, string][];
    };
    queue_counts?: Record<string, number>;
    rows: Card[];
    matches: number;
    total: number;
    model: string;
    created: string;
    ready: number;
    held: number;
    recovered: number;
    reused: number;
    calls: number;
  };
  const actions: Record<string, string> = {
    group: 'Group uses',
    clarify: 'Clarify',
    keep: 'Keep',
    add: 'Add meaning',
    split: 'Separate meanings',
    review: 'Check evidence',
  };
  let report = $state.raw<Preview>();
  const corpus = $derived(report?.strategy === 'corpus');
  let busy = $state(false);
  let error = $state('');
  let query = $state(''),
    category = $state(''),
    mode = $state('');
  let page = $state(1);
  let pending: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout>;
  async function load(next = 1) {
    clearTimeout(timer);
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    busy = true;
    error = '';
    try {
      const data = await request<Preview>(
        '/api/review/senses?' +
          new URLSearchParams({ mode, q: query, filter: category, page: String(next) }),
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) {
        report = data;
        page = next;
      }
    } catch (e) {
      if (!controller.signal.aborted) error = errorMessage(e);
    } finally {
      if (!controller.signal.aborted) busy = false;
    }
  }
  onMount(() => {
    void load();
    return () => {
      clearTimeout(timer);
      pending?.abort();
    };
  });
</script>

<section class="space-y-4" aria-label="Sense comparison">
  <div class="flex gap-2 items-center justify-between flex-wrap">
    <h2 class="text-2xl font-bold">Sense comparison</h2>
    <button
      class="btn btn-sm btn-outline"
      disabled={busy}
      onclick={() => {
        mode = '';
        void load();
      }}>Refresh</button
    >
  </div>
  {#if error}<p role="alert" class="alert alert-error">{error}</p>{/if}
  {#if busy}<p role="status">Loading comparison…</p>{/if}
  {#if report?.available}
    <div class="surface p-4 space-y-3">
      <div class="flex gap-2 flex-wrap items-center">
        <span class="kicker">{report.mode === 'pilot' ? 'Pilot' : 'Full dictionary'}</span>
        {#if report.has_previous}
          <button
            class="btn btn-ghost btn-sm"
            onclick={() => {
              mode = report?.previous ? 'pilot' : 'previous';
              query = '';
              category = '';
              void load();
            }}>{report.previous ? 'Latest pilot' : 'Previous pilot'}</button
          >
        {/if}
        {#if report.has_full}
          <button
            class="btn btn-ghost btn-sm"
            onclick={() => {
              mode = report?.mode === 'pilot' ? 'full' : 'pilot';
              query = '';
              category = '';
              void load();
            }}
          >
            {report.mode === 'pilot' ? 'View full review' : 'View pilot'}
          </button>
        {/if}
      </div>
      {#if report.previous}<p class="text-warning">Archived pilot for comparison only</p>{/if}
      {#if corpus}
        <p class="text-sm">
          {#if report.added_uses != null}
            C groups book-supported uses into general meanings. Expand a group for examples and evidence.
          {:else}
            C uses textbook evidence for meanings and original practice sentences for examples.
          {/if}
          {#if report.mode === 'pilot'}A separate quality vote cannot change C.{/if}
        </p>
        <div class="flex gap-2 flex-wrap text-sm">
          {#if report.added_uses != null}
            <span class="badge badge-outline">{report.added_uses} new uses</span>
            <span class="badge badge-outline">{report.reference_uses} uses under patterns and expressions</span>
          {/if}
          <span class="badge badge-outline">{report.added_senses} new meanings</span>
          <span class="badge badge-outline">{report.unchanged} unchanged entries</span>
          {#if report.verified_windows != null}
            <span class="badge badge-outline">{report.verified_windows} of {report.new_windows} new passages verified</span>
            {#if report.partial_cards}<span class="badge badge-warning">{report.partial_cards} partial {report.partial_cards === 1 ? 'card' : 'cards'} held</span>{/if}
          {/if}
          {#if report.mode === 'pilot'}
            {#if report.verified_windows != null}
              <span>{report.compared} complete comparisons</span>
              {#if report.partial_comparisons}
                <span>Partial comparisons excluded from votes · {report.partial_comparisons}</span>
              {/if}
            {/if}
            {#each ['A', 'C', 'tie', 'review'] as choice}
              <span class="badge badge-outline">{labels[choice]} · {report.preferences?.[choice] ?? 0}</span>
            {/each}
          {/if}
        </div>
      {:else if report.preferences}
        <p class="text-sm">
          The same model compares all three versions after drafting C from the textbook alone. Its
          preferences are advisory.
        </p>
        <div class="flex gap-2 flex-wrap text-sm">
          {#each ['A', 'B', 'C', 'tie', 'review'] as choice}
            <span class="badge badge-outline"
              >{labels[choice]} · {report.preferences[choice] ?? 0}</span
            >
          {/each}
        </div>
        <p class="text-xs opacity-80">
          {report.compared} complete comparisons · {report.total - (report.compared ?? 0)} incomplete
          or missing a current meaning · {report.strategy} strategy
        </p>
      {/if}
      {#if report.expression_completion}
        {@const plan = report.expression_completion}
        <div class="border-t border-base-300 pt-3 space-y-2">
          <h3 class="font-semibold">Expression completion</h3>
          <p>{plan.created} new expressions · {plan.updated} extended · {plan.links} component links · {plan.references} book references</p>
          {#if plan.created || plan.updated}
            <button class="btn btn-outline btn-sm" onclick={() => {
              query = '';
              category = 'expressions';
              void load();
            }}>Inspect expression changes</button>
            {#if report.active !== report.revision}
              <p class="text-sm">Publication adds these records to the dictionary. Disabling the reading view keeps them.</p>
            {/if}
          {/if}
          {#if plan.held}
            <details class="text-sm">
              <summary class="cursor-pointer">{plan.held} expression candidates held separately</summary>
              {#each plan.issues as [phrase, reason]}
                <p class="mt-1"><strong lang="ru">{phrase}</strong> · {reason}</p>
              {/each}
            </details>
          {/if}
        </div>
      {/if}
      <p class="text-lg font-semibold">
        {report.total} entries · {report.ready} {corpus ? 'verified cards' : 'proposed changes'} · {report.held} held
      </p>
      <p class="text-sm">
        {#if report.mode === 'pilot'}Sample only. No changes have been applied.
        {:else if report.active === report.revision}This reading view is active.
        {:else}Preview only. Publication requires terminal confirmation.{/if}
        Original meanings, examples and relationships retain their IDs.
      </p>
      <p class="text-xs opacity-70">
        {report.model} · {report.calls} calls · {report.reused} entries fully reused · {report.recovered ??
          0} saved suggestions · {report.revision.slice(0, 12)}
      </p>
    </div>
    <div class="flex gap-2 flex-wrap items-center">
      <input
        class="input grow min-w-0 w-36"
        type="search"
        placeholder="Find a word or ID"
        aria-label="Find a word or ID"
        bind:value={query}
        oninput={() => {
          clearTimeout(timer);
          timer = setTimeout(() => void load(), 220);
        }}
      />
      <select
        class="select w-auto max-w-full"
        aria-label="Filter comparisons"
        value={category}
        onchange={(e) => {
          category = e.currentTarget.value;
          void load();
        }}
      >
        <option value="">All entries</option>
        {#if report.preferences}
          {#each Object.entries(labels) as [key, label]}{#if key !== 'hold' && (!corpus || (key !== 'B' && report.mode === 'pilot'))}<option
                value={'prefer-' + key}>Model vote · {label}</option
              >{/if}{/each}
          <option value="technical">Technical tags</option>
          {#if !corpus || report.mode === 'pilot'}<option value="unavailable">{corpus ? 'No complete comparison' : 'No comparison verdict'}</option>{/if}
          <option value="graph">Suggested links</option>
          <option value="queue">New review list</option>
        {/if}
        <option value="ready">{corpus ? 'Verified cards' : 'Proposed changes'}</option>
        <option value="held">Held for review</option>
        {#if report.expression_completion}
          <option value="expressions">Expression changes</option>
        {/if}
        <option value="simple">One original meaning</option>
        <option value="complex">Three or more meanings</option>
        {#if corpus}
          <option value="add">New or extended</option>
          <option value="keep">Unchanged</option>
        {:else}
          {#each Object.entries(actions) as [value, label]}<option {value}>{label}</option>{/each}
        {/if}
      </select>
      <span class="text-sm opacity-70">{report.matches} matches</span>
    </div>
    {#each report.rows as card (card.id)}
      <article class="surface p-4 sm:p-5 space-y-3">
        <div class="flex flex-wrap items-center gap-2">
          {#if card.completion?.action === 'create' && report.active !== report.revision}
            <strong class="russian text-xl" lang="ru">{card.display_lemma ?? card.lemma}</strong>
          {:else}
          <a
            href={'/word/' + card.id}
            class="russian text-xl font-semibold link link-primary"
            target="_blank"
            rel="noopener noreferrer">{card.display_lemma ?? card.lemma} ↗</a
          >
          {/if}
          {#if card.reading_type && card.reading_type !== 'word'}
            <span class="badge badge-outline">{card.reading_type === 'abbreviation' ? 'Abbreviation' : 'Expression'}</span>
            {#if card.reading_type !== card.entry_type}<span class="text-xs text-warning">Stored as {card.entry_type}</span>{/if}
          {/if}
          <span class="opacity-60 text-xs">{card.pos} · #{card.id}</span>
          <span class="badge badge-outline ml-auto"
            >{card.selection ? labels[card.selection] : actions[card.action]}</span
          >
        </div>
        {#if card.completion}
          <div class="text-sm flex flex-wrap items-center gap-2">
            <strong>{card.completion.action === 'create' ? 'New expression' : 'Existing expression'}</strong>
            {#each card.completion.components as id, i}
              <a class="link link-primary russian" lang="ru" href={'/word/' + id} target="_blank" rel="noopener noreferrer">{card.completion.words[i]} ↗</a>
            {/each}
            <span>{card.completion.pages.length} new book references</span>
          </div>
        {/if}
        <div
          class={report.preferences && !corpus
            ? 'grid gap-3 lg:grid-cols-3 text-sm wrap-anywhere'
            : 'grid gap-3 md:grid-cols-2 text-sm'}
        >
          <div class="rounded-xl bg-base-200/60 p-3 space-y-3">
            <h3 class="text-xs font-semibold uppercase tracking-wide">
              {card.saved_model ? 'A · No live meaning' : 'A · Current'}
            </h3>
            {#if card.saved_model}<p class="text-warning">Saved suggestion · unconfirmed</p>{/if}
            {#each card.before as s, i}
              <div>
                <strong>{i + 1}. {s.meaning}</strong>
                {#if s.curated}<span class="badge badge-sm">Reviewed</span>{/if}
                {#if s.description}<p class="opacity-80">{s.description}</p>{/if}
                {#if s.example}
                  <div class="my-2 border-l-2 border-base-300 pl-2">
                    <p class="russian" lang="ru">{s.example[0]}</p>
                    <p class="opacity-75">{s.example[1]}</p>
                  </div>
                {/if}
                {#if s.readings.length || s.patterns.length}<p class="russian mt-1">
                    {[...s.readings, ...s.patterns].join(' · ')}
                  </p>{/if}
              </div>
            {:else}<p>{card.completion?.action === 'create' ? 'No previous entry' : 'No active meaning'}</p>{/each}
          </div>
          {#if !corpus}
          <div class="rounded-xl border border-primary/30 p-3 space-y-3">
            <h3 class="text-xs font-semibold uppercase tracking-wide text-primary">
              B · Revised · {actions[card.action]}
            </h3>
            {#each card.groups as g, i}
              <div>
                <strong>{i + 1}. {g.meaning}</strong>
                {#if g.alternatives.length}<p class="opacity-80">
                    {g.alternatives.join(' · ')}
                  </p>{/if}
                {#each g.usage as note}<p class="mt-1">{note}</p>{/each}
                <p class="text-xs opacity-60 mt-1">
                  {g.ids.length
                    ? 'From ' +
                      g.ids
                        .map((id) => '#' + (card.before.findIndex((s) => s.id === id) + 1))
                        .join(', ')
                    : 'New suggestion'}
                </p>
              </div>
            {:else}<p>
                {card.action === 'keep'
                  ? 'Keep the original meanings and examples.'
                  : 'No replacement proposed.'}
              </p>{/each}
            <p class="text-xs opacity-80">{card.reason}</p>
            {#if card.revision_hold && card.revision_hold !== card.hold}<p class="text-xs">
                B held · {card.revision_hold}
              </p>{/if}
          </div>
          {/if}
          {#if report.preferences || corpus}
            <div class="rounded-xl bg-success/5 border border-success/30 p-3 space-y-3">
              <h3 class="text-xs font-semibold uppercase tracking-wide">
                C · Fresh · {card.passages} passages
              </h3>
              {#if card.partial}
                <p class="text-sm text-warning">Partial preview · held from publication</p>
              {/if}
              {#if card.unresolved?.length}
                <details class="text-sm">
                  <summary>{card.verified_windows} of {card.new_passages} new passages verified</summary>
                  {#each card.unresolved as batch}
                    <p>Passages {batch.first}–{batch.first + batch.size - 1} · {batch.reason}</p>
                  {/each}
                </details>
              {/if}
              {#if corpus && card.established}
                <p class="text-xs">{card.established} established uses · {card.new_passages} new passages · {card.added} new meanings</p>
              {/if}
              {#if card.fresh}
                {#if card.fresh.stress || card.fresh.aspect}<p class="font-medium">
                    {[card.fresh.stress, card.fresh.aspect].filter(Boolean).join(' · ')}
                  </p>{/if}
                {#if card.reading}
                  <LearnerReading groups={card.reading} preview established={card.established ?? 0} />
                {:else}
                {#each card.fresh.senses as sense, i}
                  <div class="space-y-1">
                    <strong>{i + 1}. {sense.meaning}</strong>
                    {#if corpus && card.established && i >= card.established}<span class="badge badge-sm">New</span>{/if}
                    {#if sense.description}<p>{sense.description}</p>{/if}
                    {#each sense.patterns as pattern}<p class="russian" lang="ru">
                        {pattern}
                      </p>{/each}
                    {#each sense.examples as example}
                      <div class="pl-2 border-l-2 border-success/40">
                        <p lang="ru" class="russian">{example.russian}</p>
                        <p class="opacity-75">{example.english}</p>
                      </div>
                    {/each}
                    <p class="text-xs opacity-80">{Object.values(sense.tags).flat().join(' · ')}</p>
                    <a
                      class="link text-xs"
                      href={'/textbook-page/' + sense.evidence.page}
                      target="_blank"
                      rel="noopener noreferrer"
                      >Evidence · Book {sense.evidence.book} · PDF {sense.evidence.pdf} ↗</a
                    >
                  </div>
                {/each}
                <p class="text-xs opacity-80">{card.fresh.reason}</p>
                {/if}
              {/if}
              {#if card.problem && card.problem !== card.hold}<p>{card.problem}</p>{/if}
            </div>
          {/if}
        </div>
        {#if card.judgment}
          <div class="text-sm space-y-1">
            <b>{card.partial ? 'Partial comparison' : 'Model vote'} · {labels[card.judgment.prefer]} · {card.judgment.confidence}</b>
            <p>{card.judgment.reason}</p>
            {#each card.judgment.issues as issue}<p>• {issue}</p>{/each}
          </div>
        {/if}
        {#if card.editorial && (card.editorial.links.length || card.editorial.history.length || card.editorial.checks.length || card.editorial.families.length)}
          <details class="text-sm space-y-2">
            <summary class="cursor-pointer font-medium"
              >{card.editorial.links.length} suggested links · {card.editorial.history.length} review
              records · preview only</summary
            >
            {#if card.editorial.families.length}<p>
                Current families · {card.editorial.families
                  .map((f) => f.filter(Boolean).join(' · '))
                  .join(', ')}
              </p>{/if}
            {#if card.editorial.checks.length}<p>
                Check {card.editorial.checks.join(', ')} against {card.editorial.readings.join(
                  ', ',
                ) || 'no saved stress'} · {card.editorial.aspect || 'no saved aspect'}
              </p>{/if}
            {#each card.editorial.links as link}
              <div class="border-l-2 pl-2">
                <b>{card.reading ? 'Use ' : 'C'}{link.sense + 1} · {link.kind.replaceAll('_', ' ')} · {link.target}</b>
                <p>{link.reason}</p>
                <small>{link.state} {link.previous.join(', ')}</small>
              </div>
            {/each}
            <p class="text-xs">
              {card.editorial.history.map((h) => h.ref + ' · ' + h.status).join(' / ')}
            </p>
          </details>
        {/if}
        {#if card.hold}<p class="text-sm pl-2 border-l-2 border-warning">
            <b>Held</b> · {card.hold}
          </p>{/if}
        <details class="text-xs">
          <summary class="cursor-pointer opacity-70"
            >{card.examples} examples · {card.links} links · {card.confidence} confidence</summary
          >
          {#if card.verified}<p class="pt-2">Second reading · {card.verified.reason}</p>{/if}
          <p class="pt-2">
            {card.saved_model
              ? 'Saved by ' + card.saved_model
              : 'Source meaning IDs · ' + card.before.map((s) => s.id).join(', ')}
          </p>
        </details>
      </article>
    {/each}
    {#if report.matches > 24}
      <nav class="flex justify-between items-center gap-2">
        <button class="btn btn-outline" disabled={busy || page === 1} onclick={() => load(page - 1)}
          >Previous</button
        >
        <span>{page} / {Math.ceil(report.matches / 24)}</span>
        <button
          class="btn btn-outline"
          disabled={busy || page * 24 >= report.matches}
          onclick={() => load(page + 1)}>Next</button
        >
      </nav>
    {/if}
  {:else if report && !busy}
    <p class="surface p-4">
      No sample yet. Run <code>./process.sh senses compare</code> in the server terminal, then refresh.
    </p>
  {/if}
</section>
