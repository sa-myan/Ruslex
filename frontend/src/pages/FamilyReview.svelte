<script lang="ts">
  import { editMode } from '../lib/session';
  import { onMount, onDestroy } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage, isAbortError } from '../lib/errors';
  import { readState, writeState } from '../lib/pageState';
  import ReviewActions from '../components/ReviewActions.svelte';
  import EvidenceText from '../components/EvidenceText.svelte';
  import { evidenceHref } from '../lib/evidence';
  type Proposal = {
    family_key: string | null;
    label: string;
    description: string;
    branch: string;
    prefix: string;
    usage_note: string;
    parent_id: number | null;
    reason: string;
    confidence: string;
  };
  type Item = {
    id: number;
    lexeme_id: number;
    lemma: string;
    pos: string;
    model: string;
    status: string;
    reason: string;
    stale: boolean;
    proposal: Proposal;
    source: {
      word: { senses: { id: number; meaning: string }[] };
      candidates: { id: number; lemma: string; pos: string }[];
    };
    source_pages: {
      page_id: number;
      title: string;
      surface: string;
      context: string;
      pdf_page: number;
    }[];
  };
  type Result = { item: Item | null; total: number; counts: Record<string, number> };
  let queue = $state(readState('family-queue', 'pending')),
    after = $state(0),
    result = $state<Result | null>(null),
    proposal = $state<Proposal | null>(null),
    busy = $state(false),
    error = $state('');
  const lockedDraft = $derived(
    !$editMode && proposal && JSON.stringify(proposal) !== JSON.stringify(result?.item?.proposal),
  );
  let controller: AbortController | undefined;
  let version = 0;
  $effect(() => writeState('family-queue', queue));
  async function load() {
    controller?.abort();
    controller = new AbortController();
    const current = ++version;
    busy = true;
    error = '';
    const timer = setTimeout(() => controller?.abort(), 30000);
    try {
      const next = await request<Result>(
        `/api/family-review/next?${new URLSearchParams({ queue, after: String(after) })}`,
        { signal: controller.signal },
      );
      if (current === version) {
        result = next;
        proposal = next.item ? structuredClone(next.item.proposal) : null;
      }
    } catch (e) {
      if (current === version)
        error = isAbortError(e)
          ? 'The family queue could not be loaded. Retry when ready.'
          : errorMessage(e);
    } finally {
      clearTimeout(timer);
      if (current === version) busy = false;
    }
  }
  onMount(() => {
    void load();
  });
  onDestroy(() => controller?.abort());
  async function decide(action: string) {
    const item = result?.item;
    if (!item || busy || (action === 'approve' && lockedDraft)) return;
    busy = true;
    error = '';
    try {
      await mutate(`/api/family-review/${item.id}/decision`, 'PATCH', {
        action,
        ...(action === 'approve' ? { proposal } : {}),
      });
      after = 0;
      await load();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function skip() {
    if (!result?.item) return;
    after = result.item.id;
    await load();
  }
</script>

<svelte:head><title>Word family review | Ruslex</title></svelte:head>
<h2 class="text-3xl font-bold">Word family review</h2>
<p class="opacity-70 my-3">
  AI suggestions for modern root families, prefix branches and direct derivation. Turn on Edit mode
  to change a proposal before approving it.
</p>
<label class="field my-4"
  ><span>Queue</span><select
    bind:value={queue}
    onchange={() => {
      after = 0;
      void load();
    }}
    ><option value="pending">Uncertain proposals</option><option value="deferred">Deferred</option
    ><option value="done">Saved decisions and automatic assignments</option></select
  ></label
>
<p class="text-sm opacity-65">{busy ? 'Loading…' : `${result?.total ?? 0} items`}</p>
{#if error}<div role="alert" class="alert alert-error my-3">
    {error}<button class="btn btn-sm" onclick={() => load()}>Retry</button>
  </div>{/if}
{#if result?.item && proposal}
  {@const item = result.item}
  <h3 class="text-xl font-semibold russian mt-5">
    <a class="link" href={`/word/${item.lexeme_id}`} target="_blank" rel="noopener noreferrer"
      >{item.lemma} ↗</a
    >
  </h3>
  <p>{item.source.word.senses.map((s) => s.meaning).join('; ')}</p>
  <span class="badge badge-sm mt-2">AI · {item.proposal.confidence}</span>
  {#if item.status === 'approved' || item.status === 'auto_applied' || item.status === 'rejected'}
    <ReviewActions
      subject={item.lemma}
      {busy}
      actions={[
        { label: 'Undo', key: 'u', run: () => decide('undo') },
        { label: 'Skip', key: 's', run: skip },
      ]}
    />
  {:else}
    <ReviewActions
      subject={item.lemma}
      {busy}
      actions={[
        {
          label: 'Approve',
          key: 'a',
          variant: 'btn-success',
          disabled: item.stale || Boolean(lockedDraft),
          run: () => decide('approve'),
        },
        { label: 'Reject', key: 'r', run: () => decide('reject') },
        { label: 'Defer', key: 'd', run: () => decide('defer') },
        { label: 'Skip', key: 's', run: skip },
      ]}
    />
  {/if}
  {#if item.stale}<p class="alert alert-warning">
      The word or family changed since this suggestion. Rescan before approving.
    </p>{/if}
  <p class="text-sm my-3">{item.proposal.reason}</p>
  <p class="text-sm opacity-70">AI check: {item.reason}</p>
  {#if lockedDraft}
    <p class="text-sm">
      Turn on Edit mode to approve your changes or <button
        class="link"
        onclick={() => (proposal = $state.snapshot(item.proposal))}
        >restore the original proposal</button
      >.
    </p>
  {/if}
  <fieldset
    class="surface p-4 my-4 space-y-3"
    disabled={!$editMode || busy || !['pending', 'deferred'].includes(item.status)}
  >
    <label class="field"
      ><span>Family key</span><input bind:value={proposal.family_key} maxlength="100" /></label
    >
    <label class="field"
      ><span>Family label</span><input bind:value={proposal.label} maxlength="150" /></label
    >
    <label class="field"
      ><span>Shared meaning</span><textarea bind:value={proposal.description} maxlength="2000"
      ></textarea></label
    >
    <label class="field"
      ><span>Prefix branch</span><input bind:value={proposal.branch} maxlength="100" /></label
    >
    <label class="field"
      ><span>Prefix</span><input bind:value={proposal.prefix} maxlength="40" /></label
    >
    <label class="field"
      ><span>Meaning and usage in this branch</span><textarea
        bind:value={proposal.usage_note}
        maxlength="1500"
      ></textarea></label
    >
    <label class="field"
      ><span>Directly derived from (optional)</span><select bind:value={proposal.parent_id}
        ><option value={null}>No direct derivation asserted</option
        >{#each item.source.candidates as candidate (candidate.id)}<option value={candidate.id}
            >{candidate.lemma} · {candidate.pos}</option
          >{/each}</select
      ></label
    >
  </fieldset>
  {#if item.source_pages.length}<section class="surface p-4 my-4">
      <h4 class="font-semibold">Textbook evidence</h4>
      {#each item.source_pages as source, i (i)}<article class="border-t py-3 mt-2">
          <small>{source.title} · PDF {source.pdf_page}</small>
          <a
            class="link text-sm"
            href={evidenceHref(source.page_id, item.lexeme_id, source.surface)}
            target="_blank"
            rel="noopener noreferrer">Full page ↗</a
          >
          <p class="russian mt-2">
            <EvidenceText text={source.context} surface={source.surface} />
          </p>
        </article>{/each}
    </section>{/if}
{:else if result && !busy}<p class="my-5">No family suggestions remain in this queue.</p>{/if}
