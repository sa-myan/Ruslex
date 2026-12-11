<script lang="ts">
  import { user, workMode } from '../lib/session';
  import { navigate } from '../lib/navigation';
  interface Props {
    path: string;
  }
  let { path }: Props = $props();
  let permitted = $derived(
    path === '/query'
      ? $user?.can_query
      : path === '/operations'
        ? $user?.can_operations
        : path === '/new'
          ? $user?.can_edit
          : $user?.can_review || $user?.can_edit,
  );
</script>

<svelte:head><title>Access required | Ruslex</title></svelte:head>
<section class="surface p-5 space-y-4">
  {#if !$user?.authenticated}<h2 class="text-xl font-bold">Sign in to continue</h2>
    <button
      class="btn btn-primary"
      onclick={() => navigate(`/login?${new URLSearchParams({ next: path + location.search })}`)}
      >Sign in</button
    >
  {:else if permitted && !$workMode}<h2 class="text-xl font-bold">Enable edit and review mode</h2>
    <button
      class="btn btn-primary"
      onclick={() => {
        $workMode = true;
      }}>Enable mode</button
    >
  {:else}<h2 class="text-xl font-bold">Permission required</h2>
    <p>Your account does not have permission for this page.</p>{/if}
</section>
