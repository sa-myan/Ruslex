<script lang="ts">
  import { onMount } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { navigate } from '../lib/navigation';
  import { errorMessage } from '../lib/errors';
  type Relation = {
    id: number; source_lexeme_id: number; target_lexeme_id: number;
    source_lemma: string; target_lemma: string; source_meaning: string | null;
    target_meaning: string | null; relation_type: string;
    reason: string; notes: string; review_status: string;
    book_title: string; book_edition: string;
  };
  type Result = {
    installed: boolean; item: Relation | null; counts: Record<string, number>; total: number;
  };
  let queue = $state<'pending' | 'deferred' | 'all' | 'done'>('pending');
  let result = $state<Result | null>(null);
  let after = $state(0);
  let note = $state('');
  let error = $state('');
  let notice = $state('');
  let busy = $state(false);
  let seq = 0;
  onMount(() => { void load(); });
  async function load(): Promise<void> {
    const now = ++seq;
    busy = true;
    error = '';
    try {
      const res = await request<Result>(
        `/api/relationship-review/next?queue=${queue}&after=${after}`);
      if (seq === now) {
        result = res;
        note = res.item?.notes ?? '';
      }
    } catch (err) { if (now === seq) error = errorMessage(err); }
    finally { if (now === seq) busy = false; }
  }
  async function decide(action: 'approve' | 'reject' | 'defer'): Promise<void> {
    const id = result?.item?.id;
    if (!id || busy) return;
    busy = true;
    error = '';
    try {
      await mutate(`/api/relationship-review/${id}/decision`, 'PATCH', {
        action, notes: note,
      });
      notice = action === 'approve' ? 'Relationship added.' :
        action === 'reject' ? 'Proposal rejected.' : 'Deferred for later.';
      after = id;
      busy = false;
      await load();
    } catch (err) { error = errorMessage(err); busy = false; }
  }
  function skip(): void {
    if (!result?.item) return;
    after = result.item.id;
    void load();
  }
  function changeQueue(): void {
    after = 0; result = null; notice = '';
    void load();
  }
</script>

<div class="mb-6">
  <p class="kicker">Uncertain proposals only</p>
  <h2 class="text-2xl font-bold">Relationship review</h2>
  <p class="text-sm opacity-70 mt-2">
    Proposed links are not added until you approve them. AI decisions are suggestions,
    not independently verified facts.
  </p>
</div>
<section class="surface p-4 sm:p-5">
  <div class="flex justify-between items-center gap-3 flex-wrap">
    <label class="field">
      <span>Queue</span>
      <select bind:value={queue} onchange={changeQueue}>
        <option value="pending">Pending</option>
        <option value="deferred">Deferred</option>
        <option value="all">All unresolved</option>
        <option value="done">Previously decided</option>
      </select>
    </label>
    <span class="badge badge-outline">{result?.total ?? '—'} items</span>
  </div>
  {#if error}<p class="text-error my-3" role="alert">{error}</p>{/if}
  {#if notice}<p class="text-success my-3" role="status">{notice}</p>{/if}
  {#if busy}<span class="loading loading-spinner" aria-label="Loading"></span>{/if}
  {#if result && !result.installed}
    <p class="mt-4">No relationship proposals have been staged yet.</p>
  {:else if result?.item}
    {@const item = result.item}
    <div class="mt-5 space-y-4">
      <div class="text-xs opacity-60">{item.book_title} · {item.relation_type}</div>
      <div class="flex gap-3 items-center flex-wrap">
        <button class="link link-primary russian text-xl" onclick={() => navigate(`/word/${item.source_lexeme_id}`)}>{item.source_lemma}</button>
        <span class="opacity-60">→</span>
        <button class="link link-primary russian text-xl" onclick={() => navigate(`/word/${item.target_lexeme_id}`)}>{item.target_lemma}</button>
      </div>
      {#if item.source_meaning || item.target_meaning}
        <p class="text-sm opacity-80">{item.source_meaning ?? 'Any meaning'} ↔ {item.target_meaning ?? 'Any meaning'}</p>
      {/if}
      <p class="text-sm">{item.reason}</p>
      <label class="field w-full">
        <span>Review note (optional)</span>
        <textarea class="textarea textarea-bordered w-full" rows="2" bind:value={note} maxlength="1000"></textarea>
      </label>
      {#if item.review_status === 'pending' || item.review_status === 'deferred'}
        <div class="flex flex-wrap gap-2">
          <button class="btn btn-success" disabled={busy} onclick={() => decide('approve')}>Approve</button>
          <button class="btn btn-error" disabled={busy} onclick={() => decide('reject')}>Reject</button>
          <button class="btn btn-outline" disabled={busy} onclick={() => decide('defer')}>Defer</button>
          <button class="btn btn-ghost" disabled={busy} onclick={skip}>Skip</button>
        </div>
      {:else}
        <p class="text-sm opacity-70">Decision recorded: {item.review_status}.</p>
        <button class="btn btn-ghost" onclick={skip}>Next</button>
      {/if}
    </div>
  {:else if result}
    <p class="mt-5 opacity-70">No proposals remain in this queue.</p>
  {/if}
</section>
