<script lang="ts">
  import { navigate } from '../lib/navigation';
</script>

<svelte:head><title>Page not found | Ruslex</title></svelte:head>

<div class="surface p-8">
  Page not found. <button class="link" onclick={() => navigate('/')}>Return to dictionary</button>
</div>
