<script lang="ts">
  import { user, canEdit, setEditMode } from '../lib/session';
  import { navigate } from '../lib/navigation';
  interface Props {
    path: string;
  }
  let { path }: Props = $props();
</script>

<svelte:head><title>Access required | Ruslex</title></svelte:head>
<section class="surface p-5 space-y-4">
  {#if !$user?.authenticated}<h2 class="text-xl font-bold">Sign in to continue</h2>
    <button
      class="btn btn-primary"
      onclick={() => navigate(`/login?${new URLSearchParams({ next: path + location.search })}`)}
      >Sign in</button
    >
  {:else if path === '/new' && $canEdit}<h2 class="text-xl font-bold">
      Turn on Edit mode to add an entry
    </h2>
    <button
      class="btn btn-primary"
      onclick={() => {
        setEditMode(true);
      }}>Enable Edit mode</button
    >
  {:else}<h2 class="text-xl font-bold">Permission required</h2>
    <p>Your account does not have permission for this page.</p>{/if}
</section>
