<script lang="ts">
  import { cleanEvidence, evidenceSegments } from '../lib/evidence';
  interface Props {
    text: string;
    surface: string;
  }
  let { text, surface }: Props = $props();
</script>

{#each evidenceSegments(cleanEvidence(text), surface) as part}{#if part.hit}<mark>{part.text}</mark
    >{:else}{part.text}{/if}{/each}
