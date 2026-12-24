<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { request, mutate } from '../lib/http';
  import { errorMessage, isAbortError } from '../lib/errors';
  import { editMode } from '../lib/session';
  import { navigate } from '../lib/navigation';
  import type { WordFamily, FamilyDetail, FamilyMember, Page, EntryReference } from '../lib/types';
  import FamilyMemberForm from '../components/FamilyMemberForm.svelte';
  import EntryPicker from '../components/EntryPicker.svelte';
  let { familyId }: { familyId?: number } = $props();
  const params = new URLSearchParams(location.search);
  let query = $state(params.get('q') ?? ''),
    page = $state(Number(params.get('page')) || 1),
    includeSingletons = $state(
      params.has('singletons') ? params.get('singletons') === '1' : Number(params.get('word')) > 0,
    ),
    list = $state<Page<WordFamily> | null>(null),
    family = $state<FamilyDetail | null>(null);
  let view = $state<'branches' | 'parts'>('branches'),
    error = $state(''),
    busy = $state(false),
    editing = $state<FamilyMember | undefined>(),
    adding = $state(false),
    editDefinition = $state(false);
  let familyKey = $state(''),
    label = $state(''),
    description = $state('');
  let selected = $state<EntryReference | null>(null);
  let version = 0;
  let controller: AbortController | undefined;
  const parts: Record<string, string> = {
    VERB: 'Verbs',
    INFN: 'Verbs',
    NOUN: 'Nouns',
    ADJF: 'Adjectives',
    ADJS: 'Adjectives',
    ADVB: 'Adverbs',
  };
  let groups = $derived(
    family
      ? [
          ...new Set(
            family.members.map((m) => (view === 'branches' ? m.branch : (parts[m.pos] ?? m.pos))),
          ),
        ]
      : [],
  );
  async function load() {
    controller?.abort();
    controller = new AbortController();
    const current = ++version;
    busy = true;
    error = '';
    try {
      if (familyId) {
        const next = await request<FamilyDetail>(`/api/families/${familyId}`, {
          signal: controller.signal,
        });
        if (current === version) {
          family = next;
          familyKey = next.family_key;
          label = next.label;
          description = next.description;
        }
      } else {
        const next = await request<Page<WordFamily>>(
          `/api/families?${new URLSearchParams({ q: query, page: String(page), singletons: includeSingletons ? '1' : '0' })}`,
          { signal: controller.signal },
        );
        if (current === version) {
          list = next;
          const state = new URLSearchParams({ q: query, page: String(page) });
          const wordId = selected?.id ?? Number(params.get('word'));
          if (wordId > 0) state.set('word', String(wordId));
          if (includeSingletons || wordId > 0)
            state.set('singletons', includeSingletons ? '1' : '0');
          history.replaceState({}, '', `/families?${state}`);
        }
      }
    } catch (e) {
      if (current === version && !isAbortError(e)) error = errorMessage(e);
    } finally {
      if (current === version) busy = false;
    }
  }
  onMount(() => {
    void load();
    const wid = Number(params.get('word'));
    if (!familyId && wid > 0)
      void request<EntryReference>(`/api/lexemes/${wid}`)
        .then((w) => (selected = w))
        .catch((e) => (error = errorMessage(e)));
  });
  onDestroy(() => controller?.abort());
  async function saveDefinition() {
    busy = true;
    error = '';
    try {
      const result = await mutate<FamilyDetail>(
        `/api/families${familyId ? `/${familyId}` : ''}`,
        familyId ? 'PUT' : 'POST',
        {
          family_key: familyKey,
          label,
          description,
          ...(family ? { revision: family.revision } : {}),
        },
      );
      editDefinition = false;
      if (!familyId) navigate(`/families/${result.id}`);
      else await load();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function remove(member: FamilyMember) {
    if (!confirm(`Remove ${member.lemma} from this family? It can be restored in Undo changes.`))
      return;
    busy = true;
    error = '';
    try {
      await mutate(`/api/families/${familyId}/members/${member.id}`, 'DELETE');
      await load();
    } catch (e) {
      error = errorMessage(e);
    } finally {
      busy = false;
    }
  }
  async function saved() {
    adding = false;
    editing = undefined;
    await load();
  }
</script>

<svelte:head><title>{family?.label ?? 'Word families'} · Word families | Ruslex</title></svelte:head
>
<p class="kicker">Connected vocabulary</p>
<h2 class="text-3xl font-bold mb-3">{family?.label ?? 'Word families'}</h2>
<p class="text-sm opacity-70 mb-5">
  Modern word families, prefix branches and direct derivations. Family membership does not make
  every pair a paronym or an aspect pair.
</p>
{#if error}<div class="alert alert-error" role="alert">
    {error}<button class="btn btn-sm" onclick={() => load()}>Retry</button>
  </div>{/if}
{#if familyId}
  <a class="link" href="/families">← All families</a>
  {#if family}
    <p class="whitespace-pre-wrap my-4">{family.description}</p>
    {#if family.origin === 'ai'}<span class="badge badge-sm">AI family description</span>{/if}
    <div class="flex flex-wrap gap-2 my-4">
      <button
        class="btn btn-sm"
        class:btn-primary={view === 'branches'}
        onclick={() => (view = 'branches')}>Prefix branches</button
      >
      <button
        class="btn btn-sm"
        class:btn-primary={view === 'parts'}
        onclick={() => (view = 'parts')}>Parts of speech</button
      >
      {#if $editMode}<button
          class="btn btn-outline btn-sm"
          onclick={() => {
            adding = !adding;
            editing = undefined;
          }}>Add word</button
        ><button class="btn btn-outline btn-sm" onclick={() => (editDefinition = !editDefinition)}
          >Edit family</button
        >{/if}
    </div>
    {#if $editMode && (adding || editing)}{#key editing?.id ?? 'new'}<FamilyMemberForm
          {familyId}
          member={editing}
          onSaved={saved}
          onCancel={() => {
            adding = false;
            editing = undefined;
          }}
        />{/key}{/if}
    {#each groups as group}
      <section class="surface p-4 my-4">
        <h3 class="font-semibold text-lg russian">
          {group || (view === 'branches' ? 'General family' : 'Other words')}
        </h3>
        {#each family.members.filter((m) => (view === 'branches' ? m.branch : (parts[m.pos] ?? m.pos)) === group) as member (member.id)}
          <article class="border-t border-base-300 py-3 mt-2" id={`member-${member.id}`}>
            <a class="link link-primary russian font-semibold" href={`/word/${member.lexeme_id}`}
              >{member.lemma}</a
            >
            <span class="text-xs opacity-65 ml-2"
              >{member.pos}{member.aspect ? ` · ${member.aspect}` : ''}{member.prefix
                ? ` · ${member.prefix}`
                : ''}</span
            >
            {#if member.origin === 'ai'}<span class="badge badge-sm ml-2"
                >AI {member.reviewed ? '· reviewed' : 'suggestion'}</span
              >{/if}
            <p class="text-sm opacity-75">{member.senses.map((s) => s.meaning).join('; ')}</p>
            {#if member.usage_note}<p class="text-sm whitespace-pre-wrap mt-1">
                {member.usage_note}
              </p>{/if}
            {#if $editMode}<button
                class="btn btn-ghost btn-xs"
                onclick={() => {
                  editing = member;
                  adding = false;
                }}>Edit membership</button
              ><button class="btn btn-ghost btn-xs" disabled={busy} onclick={() => remove(member)}
                >Remove</button
              >{/if}
          </article>
        {/each}
      </section>
    {:else}<p class="my-5">This family has no saved words yet.</p>{/each}
    {#if family.relations.length}
      <section class="surface p-4 my-4">
        <h3 class="font-semibold">Connections within this family</h3>
        {#each family.relations as relation (relation.id)}<p class="my-2 text-sm">
            <a class="link russian" href={`/word/${relation.source_lexeme_id}`}
              >{relation.source_lemma}</a
            >
            {relation.relation_type === 'derivation' ? '→' : '↔'}
            <a class="link russian" href={`/word/${relation.target_lexeme_id}`}
              >{relation.target_lemma}</a
            > <span class="badge badge-sm">{relation.relation_type.replace('_', ' ')}</span>
            {#if relation.origin === 'ai'}<span class="badge badge-sm"
                >AI {relation.reviewed ? '· reviewed' : 'suggestion'}</span
              >{/if}
          </p>{/each}
        {#if $editMode}<p class="text-xs opacity-65">
            Edit direct derivation, aspect and paronym links on either word page.
          </p>{/if}
      </section>
    {/if}
  {/if}
{:else}
  <form
    class="flex gap-2 mb-4"
    onsubmit={(e) => {
      e.preventDefault();
      page = 1;
      void load();
    }}
  >
    <input
      class="input flex-1"
      aria-label="Find word families"
      bind:value={query}
      placeholder="Family or member word…"
    /><button class="btn btn-primary" disabled={busy}>Search</button>
  </form>
  <label class="flex items-center gap-2 text-sm mb-4">
    <input
      type="checkbox"
      class="checkbox checkbox-sm"
      checked={includeSingletons}
      onchange={(event) => {
        includeSingletons = event.currentTarget.checked;
        page = 1;
        void load();
      }}
    />
    Show one-member families
  </label>
  {#if $editMode}<div class="surface p-4 my-4">
      <p class="font-semibold mb-2">Add a word to an existing family</p>
      <EntryPicker {selected} onSelect={(w) => (selected = w)} />
      <p class="text-sm opacity-65 mt-2">
        Choose the family below, then set its prefix branch and usage note.
      </p>
      <button class="btn btn-outline btn-sm mt-3" onclick={() => (editDefinition = !editDefinition)}
        >Create a family</button
      >
    </div>{/if}
  {#each list?.items ?? [] as item (item.id)}
    <article class="surface p-4 my-3">
      <a class="link link-primary russian font-semibold text-lg" href={`/families/${item.id}`}
        >{item.label}</a
      ><span class="badge ml-2"
        >{item.member_count} {item.member_count === 1 ? 'word' : 'words'}</span
      >
      <p class="text-sm opacity-70 mt-1">{item.description}</p>
      {#if $editMode && selected}<details class="mt-3">
          <summary class="cursor-pointer text-sm">Add {selected.lemma} here</summary
          >{#key selected.id}<FamilyMemberForm
              familyId={item.id}
              initialWord={selected}
              onSaved={async () => {
                navigate(`/families/${item.id}`);
              }}
              onCancel={() => (selected = null)}
            />
          {/key}
        </details>{/if}
    </article>
  {:else}{#if list}<p class="my-4">No matching word families.</p>{/if}{/each}
  <div class="flex items-center gap-3 my-5">
    <button
      class="btn btn-sm"
      disabled={busy || page <= 1}
      onclick={() => {
        page--;
        void load();
      }}>Previous</button
    ><span>{list?.page ?? page} / {list?.pages ?? 1}</span><button
      class="btn btn-sm"
      disabled={busy || !list || page >= list.pages}
      onclick={() => {
        page++;
        void load();
      }}>Next</button
    >
  </div>
{/if}
{#if editDefinition && $editMode}
  <form
    class="surface p-4 my-4 space-y-3"
    onsubmit={(e) => {
      e.preventDefault();
      void saveDefinition();
    }}
  >
    <h3 class="font-semibold">{family ? 'Edit family' : 'New word family'}</h3>
    <label class="field"
      ><span>Family key</span><input
        bind:value={familyKey}
        maxlength="100"
        placeholder="писать"
        required
      /></label
    >
    <p class="text-xs opacity-65">
      Use a canonical Russian base word. Distinguish homonymous roots with a Russian qualifier after
      a colon.
    </p>
    <label class="field"
      ><span>Display label</span><input bind:value={label} maxlength="150" required /></label
    >
    <label class="field"
      ><span>Shared meaning and family notes</span><textarea
        bind:value={description}
        maxlength="2000"
      ></textarea></label
    >
    <button class="btn btn-primary btn-sm" disabled={busy}>Save family</button><button
      class="btn btn-ghost btn-sm"
      type="button"
      onclick={() => (editDefinition = false)}>Cancel</button
    >
  </form>
{/if}
