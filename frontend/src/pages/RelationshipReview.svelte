<script lang="ts">
  import EvidenceText from '../components/EvidenceText.svelte';
  import { evidenceHref } from '../lib/evidence';
  import { readState, writeState } from '../lib/pageState';
  import { onMount, untrack } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage } from '../lib/errors';
  import DecisionHistory from '../components/DecisionHistory.svelte';
  import ReviewActions from '../components/ReviewActions.svelte';
  interface Props {
    paronyms?: boolean;
    unified?: boolean;
    focusId?: number;
    initialKind?: string;
  }
  let { paronyms = false, unified = false, focusId, initialKind }: Props = $props();
  const space = $derived(unified ? 'links' : String(paronyms));
  let kind = $state(untrack(() => initialKind ?? readState<string>('rel-kind', '')));
  const filter = $derived(unified && kind ? '&kind=' + encodeURIComponent(kind) : '');
  let endpoint = $derived(
    unified ? '/api/link-review' : paronyms ? '/api/paronym-review' : '/api/relationship-review',
  );
  type Relation = {
    id: number;
    source_lexeme_id: number;
    target_lexeme_id: number;
    source_lemma: string;
    target_lemma: string;
    source_meaning: string | null;
    target_meaning: string | null;
    relation_type: string;
    reason: string;
    confidence?: string;
    notes: string;
    review_status: string;
    book_title: string;
    book_edition: string;
    source_pages: {
      page_id: number;
      pdf_page: number;
      printed_page: number;
      title: string;
      lexeme_id: number;
      lemma: string;
      surface?: string;
      context: string;
    }[];
    synonym_links?: {
      id: number;
      source_sense_id: number | null;
      target_sense_id: number | null;
      notes: string;
    }[];
    stale?: boolean;
    selected_meanings?: string[];
    source_sense_id?: number | null;
    target_sense_id?: number | null;
    choices?: { id: number; meaning: string }[][];
    revision?: string;
    synonyms?: {
      id: number;
      source_lexeme_id: number;
      source_sense_id: number | null;
      target_sense_id: number | null;
      notes: string;
    }[];
    warnings?: string[];
    source_missing?: boolean;
    target_missing?: boolean;
    original?: number;
    category?: string;
    preserved_synonym_count?: number;
  };
  type Result = {
    installed: boolean;
    item: Relation | null;
    counts: Record<string, number>;
    total: number;
  };
  type Queue = 'pending' | 'deferred' | 'all' | 'done';
  let queue = $state<Queue>(untrack(() => readState(`rel-queue:${space}`, 'pending')));
  let result = $state<Result | null>(null);
  let after = $state(untrack(() => readState(`rel-after:${space}${filter}`, 0)));
  let scope = $state<(number | null)[]>([null, null]);
  const replacements = $derived.by(() => {
    const item = result?.item;
    if (!item?.synonyms) return item?.synonym_links ?? [];
    if (!scope[0] || !scope[1]) return [];
    return item.synonyms.filter((link) => {
      const [a, b] = link.source_lexeme_id === item.source_lexeme_id ? scope : [scope[1], scope[0]];
      return link.source_sense_id === a && link.target_sense_id === b;
    });
  });
  let note = $state('');
  let error = $state('');
  let notice = $state('');
  let busy = $state(false);
  let seq = 0;
  let loadingRequest: AbortController | null = null;
  function noteKey(item: Relation) {
    return `rel-note:${unified ? item.category === 'paronyms' : paronyms}:${item.original ?? item.id}`;
  }
  $effect(() => {
    if (result?.item) writeState(noteKey(result.item), note);
  });
  onMount(() => {
    if (queue !== 'done') void load();
    return () => {
      seq++;
      loadingRequest?.abort();
    };
  });
  async function load(): Promise<void> {
    const now = ++seq;
    loadingRequest?.abort();
    const controller = new AbortController();
    loadingRequest = controller;
    let timedOut = false;
    const timeout = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 30000);
    busy = true;
    error = '';
    try {
      const res = await request<Result>(`${endpoint}/next?queue=${queue}&after=${after}${filter}`, {
        signal: controller.signal,
      });
      if (
        !res ||
        typeof res !== 'object' ||
        typeof res.installed !== 'boolean' ||
        !Number.isInteger(res.total) ||
        res.total < 0 ||
        (res.item !== null &&
          (!res.item || !Number.isInteger(res.item.id) || !Array.isArray(res.item.source_pages)))
      )
        throw new Error(
          'The review service returned an unexpected response. Reload the page or retry.',
        );
      if (res.total > 0 && !res.item)
        throw new Error(
          `This queue reports ${res.total} proposals, but they could not be loaded. Please retry.`,
        );
      if (seq === now) {
        result = res;
        scope = [res.item?.source_sense_id, res.item?.target_sense_id].map((sid, i) =>
          !res.item?.stale && res.item?.choices?.[i]?.some((c) => c.id === sid)
            ? (sid ?? null)
            : null,
        );
        note = res.item ? readState(noteKey(res.item), res.item.notes ?? '') : '';
        writeState(`rel-after:${space}${filter}`, after);
        writeState(`rel-queue:${space}`, queue);
      }
    } catch (err) {
      if (now === seq)
        error = timedOut
          ? 'Loading took too long. Check your connection and retry.'
          : errorMessage(err);
    } finally {
      clearTimeout(timeout);
      if (now === seq) {
        loadingRequest = null;
        busy = false;
      }
    }
  }
  async function decide(action: 'approve' | 'reject' | 'defer'): Promise<void> {
    const id = result?.item?.id;
    if (!id || busy) return;
    busy = true;
    error = '';
    try {
      await mutate(`${endpoint}/${id}/decision`, 'PATCH', {
        action,
        notes: note,
        ...(action === 'approve' && result?.item?.choices
          ? { scope, revision: result.item.revision }
          : {}),
      });
      notice =
        action === 'approve'
          ? 'Relationship added.'
          : action === 'reject'
            ? 'Proposal rejected.'
            : 'Deferred for later.';
      after = id;
      busy = false;
      await load();
    } catch (err) {
      error = errorMessage(err);
      busy = false;
    }
  }
  function skip(): void {
    if (!result?.item || busy) return;
    after = result.item.id;
    void load();
  }
  function undone(id: number) {
    queue = 'all';
    after = id - 1;
    notice = 'Decision undone.';
    void load();
  }
  function changeQueue(next: Queue): void {
    queue = next;
    after = 0;
    result = null;
    notice = '';
    error = '';
    writeState(`rel-queue:${space}`, queue);
    if (queue !== 'done') void load();
  }
</script>

<svelte:head
  ><title
    >{result?.item
      ? `${result.item.source_lemma} → ${result.item.target_lemma} · ${paronyms ? 'Paronym' : 'Relationship'} review | Ruslex`
      : `${paronyms ? 'Paronym' : 'Relationship'} review | Ruslex`}</title
  ></svelte:head
>

<div class="mb-6">
  <p class="kicker">{queue === 'done' ? 'Decision history' : 'Uncertain proposals only'}</p>
  <h2 class="text-2xl font-bold">{paronyms ? 'Paronym review' : 'Relationship review'}</h2>
  {#if queue !== 'done'}<p class="text-sm opacity-70 mt-2">
      {#if paronyms}
        Check the meaning and usage of these similar words. Approval adds a paronym link and
        replaces the listed synonym links. Reviewed decisions can be undone.
      {:else}
        Proposed links are not added until you approve them. AI decisions are suggestions, not
        independently verified facts.
      {/if}
    </p>{/if}
</div>
<section class="surface p-4 sm:p-5">
  <div class="flex justify-between items-center gap-3 flex-wrap">
    <label class="field">
      <span>Queue</span>
      <select
        value={queue}
        disabled={busy}
        onchange={(e) => changeQueue(e.currentTarget.value as Queue)}
      >
        <option value="pending">Pending</option>
        <option value="deferred">Deferred</option>
        <option value="all">All unresolved</option>
        <option value="done">Previously decided</option>
      </select>
    </label>
    {#if unified}
      <label class="field">
        <span>Relationship type</span>
        <select
          value={kind}
          disabled={busy}
          onchange={(e) => {
            kind = e.currentTarget.value;
            writeState('rel-kind', kind);
            changeQueue(queue);
          }}
        >
          <option value="">All types</option>
          <option value="paronym">Paronyms</option>
          <option value="synonym">Synonyms</option>
          <option value="antonym">Antonyms</option>
          <option value="derivation">Derivations</option>
          <option value="aspect_pair">Aspect pairs</option>
          <option value="related">Related words</option>
        </select>
      </label>
    {/if}
    {#if queue !== 'done'}<span class="badge badge-outline">{result?.total ?? '—'} items</span>{/if}
  </div>
  {#if queue === 'done'}
    {#key filter}
      <DecisionHistory
        {focusId}
        {endpoint}
        historyQuery={filter.replace('&', '?')}
        {details}
        onUndone={undone}
        bind:saving={busy}
      />
    {/key}
  {:else}
    {#if error}
      <p class="text-error my-3" role="alert">{error}</p>
      <button class="btn btn-outline btn-sm" disabled={busy} onclick={() => load()}>Retry</button>
    {/if}
    {#if notice}<p class="text-success my-3" role="status">{notice}</p>{/if}
    {#if busy}<p class="mt-4" role="status">
        <span class="loading loading-spinner loading-sm" aria-hidden="true"></span> Loading {queue} proposals…
      </p>{/if}
    {#if result && !result.installed}
      <p class="mt-4">No {paronyms ? 'paronym' : 'relationship'} proposals have been staged yet.</p>
    {:else if result?.item}
      {@render details(result.item)}
    {:else if result}
      <p class="mt-5 opacity-70">No proposals remain in this queue.</p>
    {/if}
  {/if}
</section>

{#snippet details(item: Relation)}
  <div class="mt-5 space-y-4">
    <div class="text-xs opacity-60">
      {item.book_title} · {item.relation_type}{item.confidence
        ? ` · AI confidence: ${item.confidence}`
        : ''}
    </div>
    <div class="flex gap-3 items-center flex-wrap">
      <a
        class="link link-primary russian text-xl"
        href={`/word/${item.source_lexeme_id}`}
        target="_blank"
        rel="noopener noreferrer">{item.source_lemma} ↗</a
      >
      <span class="opacity-60">→</span>
      <a
        class="link link-primary russian text-xl"
        href={`/word/${item.target_lexeme_id}`}
        target="_blank"
        rel="noopener noreferrer">{item.target_lemma} ↗</a
      >
    </div>
    {#if unified || queue === 'done' || item.source_meaning || item.target_meaning}
      <p class="text-sm opacity-80">
        {item.source_missing
          ? 'No active meaning'
          : item.source_meaning || (unified ? 'Meaning unspecified' : 'Any meaning')} ↔ {item.target_missing
          ? 'No active meaning'
          : item.target_meaning || (unified ? 'Meaning unspecified' : 'Any meaning')}
      </p>
    {/if}
    {#if item.selected_meanings}
      <p class="text-sm">Approved meanings · {item.selected_meanings.join(' ↔ ')}</p>
    {/if}
    {#each item.warnings ?? [] as warning}
      <p class="text-sm border-l-2 border-warning pl-2">{warning}</p>
    {/each}
    <p class="text-sm">{item.reason}</p>
    {#if item.review_status === 'pending' || item.review_status === 'deferred'}
      {#if item.choices && !item.source_missing && !item.target_missing && (item.stale || !item.source_sense_id || !item.target_sense_id)}
        {#each item.choices as options, i}
          <label class="field w-full">
            <span>Current meaning of {i === 0 ? item.source_lemma : item.target_lemma}</span>
            <select
              bind:value={scope[i]}
              disabled={busy ||
                (!item.stale && Boolean(i === 0 ? item.source_sense_id : item.target_sense_id))}
            >
              <option value={null}>Select a meaning</option>
              {#each options as option}
                <option value={option.id}>{option.meaning}</option>
              {/each}
            </select>
          </label>
        {/each}
      {/if}
      <ReviewActions
        subject={`${item.source_lemma} → ${item.target_lemma}`}
        {busy}
        actions={[
          {
            label: 'Approve',
            key: 'a',
            variant: 'btn-success',
            disabled: item.choices ? !scope[0] || !scope[1] : item.stale,
            run: () => decide('approve'),
          },
          { label: 'Reject', key: 'r', variant: 'btn-error', run: () => decide('reject') },
          { label: 'Defer', key: 'd', run: () => decide('defer') },
          { label: 'Skip', key: 's', variant: 'btn-ghost', run: skip },
        ]}
      />
    {/if}
    {#if item.stale && (item.review_status === 'pending' || item.review_status === 'deferred')}
      <p class="text-warning text-sm" role="status">
        Words, meanings or synonym links changed since this audit.
        {#if item.choices}Check the evidence and select both current meanings before approval.
        {:else}Run a fresh audit to approve a current proposal.{/if}
      </p>
    {/if}
    {#if queue !== 'done'}
      {@const preserved = item.synonyms
        ? item.synonyms.length - replacements.length
        : item.preserved_synonym_count}
      {#if preserved}<p class="text-sm opacity-65">
          {preserved} synonym link(s) in other scopes will be preserved.
        </p>{/if}
      {#if replacements.length}
        <div class="border border-base-300 rounded-lg p-3 text-sm">
          <h4 class="font-semibold">
            Synonym links replaced on approval ({replacements.length})
          </h4>
          {#each replacements as link (link.id)}
            <p class="mt-2">
              #{link.id} · {link.source_sense_id === null && link.target_sense_id === null
                ? 'Whole entries'
                : `Meaning IDs ${link.source_sense_id ?? 'any'} ↔ ${link.target_sense_id ?? 'any'}`}
              {#if link.notes}<span class="opacity-65"> · {link.notes}</span>{/if}
            </p>
          {/each}
        </div>
      {/if}
      <label class="field w-full">
        <span>Review note (optional)</span>
        <textarea
          class="textarea textarea-bordered w-full"
          rows="2"
          bind:value={note}
          maxlength="1000"
        ></textarea>
      </label>
    {:else if item.notes}
      <p class="text-sm whitespace-pre-wrap break-words">
        <strong>Review note</strong> · {item.notes}
      </p>
    {/if}
    {#if item.source_pages.length}
      <div>
        <h4 class="font-semibold mb-2">Textbook evidence</h4>
        <!-- A word can have multiple attested forms on the same textbook page. -->
        {#each item.source_pages as page (JSON.stringify( [page.page_id, page.lexeme_id, page.surface ?? page.context] ))}
          <div class="border-t border-base-300 py-2">
            <small class="opacity-65"
              >{page.lemma} · {page.title} · PDF {page.pdf_page} · printed {page.printed_page}</small
            >
            <a
              class="link link-primary text-xs ml-2"
              href={evidenceHref(page.page_id, page.lexeme_id, page.surface ?? page.lemma)}
              target="_blank"
              rel="noopener noreferrer">Full page ↗</a
            >
            <p class="russian text-sm mt-1">
              <EvidenceText text={page.context} surface={page.surface ?? page.lemma} />
            </p>
          </div>
        {/each}
      </div>
    {/if}
  </div>
{/snippet}
