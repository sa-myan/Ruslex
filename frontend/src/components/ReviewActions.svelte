<script lang="ts">
  import { reviewShortcut } from '../lib/reviewActions';
  import type { ReviewAction } from '../lib/reviewActions';

  interface Props { subject: string; actions: ReviewAction[]; busy: boolean }
  let { subject, actions, busy }: Props = $props();
  let toolbar: HTMLDivElement;

  function onKey(event: KeyboardEvent): void {
    if (toolbar?.closest('[inert]')) return;
    const action = reviewShortcut(event, actions, busy);
    if (!action) return;
    event.preventDefault();
    void action.run();
  }
</script>

<svelte:window onkeydown={onKey} />

<div bind:this={toolbar} class="review-actions" role="group" aria-label="Review actions">
  <p class="font-semibold text-sm break-words mb-2">{subject}</p>
  <div class="flex flex-wrap gap-2">
    {#each actions as action (action.label)}
      <button type="button" class={`btn btn-sm ${action.variant ?? 'btn-outline'}`}
        disabled={busy || action.disabled}
        aria-keyshortcuts={action.key}
        title={action.key ? `${action.label} (${action.key.toUpperCase()})` : action.label}
        onclick={() => action.run()}>
        {action.label}
        {#if action.key}<kbd class="text-xs opacity-65">{action.key.toUpperCase()}</kbd>{/if}
      </button>
    {/each}
  </div>
</div>

<style>
  .review-actions {
    position: sticky;
    top: calc(4.5rem + env(safe-area-inset-top, 0px));
    z-index: 20;
    padding: 0.75rem;
    margin-block: 1rem;
    background: var(--color-base-100);
    border: 1px solid var(--color-base-300);
    border-radius: 0.75rem;
    box-shadow: 0 2px 6px rgb(0 0 0 / 0.1);
  }
</style>
