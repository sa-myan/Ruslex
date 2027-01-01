<script lang="ts">
  import type { Origin } from '../lib/types';
  let { origin = 'unknown', reviewed = false }: Origin = $props();
</script>

{#if origin !== 'human'}<span class="text-xs opacity-60 whitespace-nowrap"
    >{origin === 'ai' ? 'AI' : origin === 'source' ? 'Source' : 'Unverified'}{reviewed
      ? ' · reviewed'
      : ''}</span
  >{/if}
