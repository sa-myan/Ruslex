<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { currentPath, navigate, navigationKey } from './lib/navigation';
  import { editMode, reviewMode, refreshUser, user } from './lib/session';
  import { clearPrivateState } from './lib/pageState';
  import { mutate } from './lib/http';
  import { errorMessage } from './lib/errors';
  import { theme, toggleTheme } from './lib/theme';

  import Sidebar from './components/layout/Sidebar.svelte';
  import Search from './pages/Search.svelte';
  import Entry from './pages/Entry.svelte';
  import References from './pages/References.svelte';
  import TextbookPage from './pages/TextbookPage.svelte';
  import Books from './pages/Books.svelte';
  import Stats from './pages/Stats.svelte';
  import Review from './pages/Review.svelte';
  import ReviewInbox from './pages/ReviewInbox.svelte';
  import RelationshipReview from './pages/RelationshipReview.svelte';
  import PronunciationReview from './pages/PronunciationReview.svelte';
  import NewEntry from './pages/NewEntry.svelte';
  import Constructions from './pages/Constructions.svelte';
  import ConstructionReview from './pages/ConstructionReview.svelte';
  import SenseCleanup from './pages/SenseCleanup.svelte';
  import Login from './pages/Login.svelte';
  import NotFound from './pages/NotFound.svelte';
  import AccessPage from './pages/AccessPage.svelte';
  import Operations from './pages/Operations.svelte';
  import Recovery from './pages/Recovery.svelte';
  import ContentReview from './pages/ContentReview.svelte';
  import Families from './pages/Families.svelte';
  import FamilyReview from './pages/FamilyReview.svelte';
  import Relationships from './pages/Relationships.svelte';
  import QueryConsole from './pages/QueryConsole.svelte';

  let ready = $state(false);
  let menuOpen = $state(false);
  let desktopSidebar = $state(false);
  let headerVisible = $state(true);
  let error = $state('');
  let menuButton = $state<HTMLButtonElement>();

  let path = $derived($currentPath);
  let wordMatch = $derived(path.match(/^\/word\/(\d+)(\/references)?$/));
  let textbookPageMatch = $derived(path.match(/^\/textbook-page\/(\d+)$/));
  let constructionMatch = $derived(path.match(/^\/construction\/(\d+)$/));
  let familyMatch = $derived(path.match(/^\/families\/(\d+)$/));
  let bookMatch = $derived(path.match(/^\/books\/(\d+)$/));
  $effect(() => {
    document.body.classList.toggle('ruslex-drawer-open', menuOpen && !desktopSidebar);
  });

  function closeMenu(): void {
    const shouldRestoreFocus = menuOpen && !desktopSidebar;
    menuOpen = false;
    if (shouldRestoreFocus) {
      void tick().then(() => menuButton?.focus());
    }
  }

  function goTo(path: string): void {
    closeMenu();
    headerVisible = true;
    navigate(path);
  }

  async function openMenu(): Promise<void> {
    menuOpen = true;
    headerVisible = true;
    await tick();
    document.querySelector<HTMLElement>('#ruslex-navigation a')?.focus();
  }

  async function logout(): Promise<void> {
    try {
      await mutate('/api/auth/logout', 'POST');
      clearPrivateState();
      await refreshUser();
      goTo('/');
    } catch (err) {
      error = errorMessage(err);
    }
  }

  onMount(() => {
    let previousY = window.scrollY;
    const layout = window.matchMedia('(min-width: 1024px) and (orientation: landscape)');

    function updateLayout(): void {
      desktopSidebar = layout.matches;
      if (desktopSidebar) closeMenu();
    }

    function updateHeader(): void {
      const currentY = window.scrollY;
      const movement = currentY - previousY;

      if (currentY < 90 || menuOpen) headerVisible = true;
      else if (movement > 8) headerVisible = false;
      else if (movement < -8) headerVisible = true;

      if (Math.abs(movement) > 8) previousY = currentY;
    }

    function handleKeys(event: KeyboardEvent): void {
      if (!menuOpen || desktopSidebar) return;

      if (event.key === 'Escape') {
        closeMenu();
      }
      if (event.key !== 'Tab') return;

      const drawer = document.getElementById('ruslex-navigation');
      const elements = Array.from(
        drawer?.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled])',
        ) ?? [],
      ).filter((item) => item.getClientRects().length > 0);
      if (!elements.length) return;

      const first = elements[0];
      const last = elements[elements.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    updateLayout();
    layout.addEventListener('change', updateLayout);
    window.addEventListener('scroll', updateHeader, { passive: true });
    window.addEventListener('keydown', handleKeys);

    void refreshUser()
      .catch((err) => {
        error = errorMessage(err);
      })
      .finally(() => {
        ready = true;
      });

    return () => {
      layout.removeEventListener('change', updateLayout);
      window.removeEventListener('scroll', updateHeader);
      window.removeEventListener('keydown', handleKeys);
      document.body.classList.remove('ruslex-drawer-open');
    };
  });
</script>

<svelte:head>
  <meta name="description" content="A learner-friendly Russian vocabulary library" />
</svelte:head>

<div class="app-shell bg-base-200/70">
  {#if menuOpen && !desktopSidebar}
    <button class="app-backdrop" aria-label="Close navigation" onclick={closeMenu}></button>
  {/if}

  <Sidebar
    isOpen={menuOpen}
    isDesktop={desktopSidebar}
    onNavigate={goTo}
    onClose={closeMenu}
    onLogout={logout}
  />

  <div class="app-content" inert={menuOpen && !desktopSidebar}>
    <header
      class="app-header bg-base-100 border-b border-base-300"
      class:header-hidden={!headerVisible && !menuOpen}
    >
      <div class="px-4 md:px-8 py-3 flex items-center justify-between gap-3">
        <div class="flex items-center gap-2 min-w-0">
          <button
            bind:this={menuButton}
            class="btn btn-ghost btn-square menu-trigger"
            aria-label="Open navigation menu"
            aria-controls="ruslex-navigation"
            aria-expanded={menuOpen}
            onclick={openMenu}>☰</button
          >
          <span class="font-semibold opacity-80 truncate">Russian language desk</span>
        </div>
        <button
          class="btn btn-ghost btn-sm shrink-0"
          onclick={toggleTheme}
          aria-label={`Switch to ${$theme === 'dark' ? 'light' : 'dark'} theme`}
          title={`Switch to ${$theme === 'dark' ? 'light' : 'dark'} theme`}
          >{$theme === 'dark' ? '☀ Light' : '☾ Dark'}</button
        >
      </div>
    </header>

    <main class="content-wrap px-4 py-6 md:p-10">
      {#key $navigationKey}
        {#if error}<div class="alert alert-error mb-4" role="alert">{error}</div>{/if}
        {#if !ready}
          <div class="loading loading-spinner"></div>
        {:else if path === '/'}
          <Search />
        {:else if textbookPageMatch}
          {#key textbookPageMatch[1]}<TextbookPage pageId={Number(textbookPageMatch[1])} />{/key}
        {:else if path === '/books'}
          <Books />
        {:else if bookMatch}
          {#key bookMatch[1]}<TextbookPage bookId={Number(bookMatch[1])} />{/key}
        {:else if wordMatch && wordMatch[2]}
          {#key wordMatch[1]}<References wordId={Number(wordMatch[1])} />{/key}
        {:else if wordMatch}
          {#key wordMatch[1]}<Entry wordId={Number(wordMatch[1])} />{/key}
        {:else if path === '/recovery' && ($user?.can_review || $user?.can_edit)}
          <Recovery />
        {:else if path === '/content-review' && $user?.can_review}
          <ContentReview />
        {:else if path === '/operations' && $user?.can_operations}
          <Operations />
        {:else if path === '/families'}
          <Families />
        {:else if familyMatch}
          <Families familyId={Number(familyMatch[1])} />
        {:else if path === '/family-review' && $editMode}
          <FamilyReview />
        {:else if path === '/relationships'}
          <Relationships />
        {:else if path === '/stats'}
          <Stats />
        {:else if constructionMatch}
          <Constructions constructionId={Number(constructionMatch[1])} />
        {:else if path === '/constructions'}
          <Constructions />
        {:else if path === '/query' && $user?.can_query}
          <QueryConsole />
        {:else if path === '/construction-review' && $reviewMode}
          <ConstructionReview />
        {:else if path === '/review-inbox' && ($reviewMode || $editMode)}
          <ReviewInbox />
        {:else if path === '/paronym-review' && $editMode}
          <RelationshipReview paronyms />
        {:else if path === '/relationship-review' && $editMode}
          <RelationshipReview />
        {:else if path === '/review' && $reviewMode}
          <Review />
        {:else if path === '/sense-cleanup' && $editMode}
          <SenseCleanup />
        {:else if path === '/pronunciation-review' && $editMode}
          <PronunciationReview />
        {:else if path === '/new' && $editMode}
          <NewEntry />
        {:else if path === '/login'}
          <Login />
        {:else if ['/query', '/review-inbox', '/review', '/paronym-review', '/relationship-review', '/sense-cleanup', '/pronunciation-review', '/construction-review', '/new', '/recovery', '/content-review', '/operations'].includes(path)}
          <AccessPage {path} />
        {:else}
          <NotFound />
        {/if}
      {/key}
    </main>
  </div>
</div>
