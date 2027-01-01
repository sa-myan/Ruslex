<script lang="ts">
  import type { LearnerGroup } from '../lib/types';

  let {
    groups,
    preview = false,
    established = 0,
  }: {
    groups: LearnerGroup[];
    preview?: boolean;
    established?: number;
  } = $props();

  const headings: Record<string, string> = {
    main: '',
    prepositional: 'Prepositional',
    accusative: 'Accusative',
    genitive: 'Genitive',
    dative: 'Dative',
    instrumental: 'Instrumental',
    nominative: 'Nominative',
    other: 'Other functions',
    verbs: 'Verb patterns',
    nominals: 'Noun and adjective patterns',
    expressions: 'Fixed expressions',
  };
  const references = ['verbs', 'nominals', 'expressions'];
  const sections = $derived(Array.from(new Set(groups.map((g) => g.section ?? 'main'))));
</script>

{#snippet examples(group: LearnerGroup)}
  {#each group.examples ?? [] as example}
    <div class="pl-3 border-l-2 border-success/40">
      <p class="russian" lang="ru">{example.russian}</p>
      <p class="text-sm opacity-75">{example.english}</p>
    </div>
  {/each}
{/snippet}

{#snippet uses(group: LearnerGroup)}
  <details class="text-sm">
    <summary class="cursor-pointer text-primary">
      {group.uses?.length ?? 0}
      {group.uses?.length === 1 ? 'use' : 'uses'} · examples{preview ? ' and evidence' : ''}
    </summary>
    {#each group.uses ?? [] as use}
      <div class="space-y-1 py-2 border-b border-base-300 last:border-b-0">
        <p>
          {#if preview}<span class="opacity-65">Use {use.number} · </span>{/if}
          <strong>{use.meaning}</strong>
          {#if established && use.number > established}<span class="badge badge-sm">New</span>{/if}
        </p>
        {#if use.description}<p>{use.description}</p>{/if}
        {#each use.patterns as pattern}
          <p class="russian" lang="ru">{pattern}</p>
        {/each}
        {#each use.examples as pair}
          <p lang="ru" class="russian">{pair.russian}</p>
          <p class="opacity-75">{pair.english}</p>
        {/each}
        {#if preview}
          <a
            class="link text-xs"
            href={'/textbook-page/' + use.evidence.page}
            target="_blank"
            rel="noopener noreferrer"
            >Evidence · Book {use.evidence.book} · PDF {use.evidence.pdf} ↗</a
          >
          {#each use.pattern_evidence ?? [] as source}
            <a
              class="link text-xs block"
              href={'/textbook-page/' + source.page}
              target="_blank"
              rel="noopener noreferrer"
              >{source.pattern} · Book {source.book} · PDF {source.pdf} ↗</a
            >
          {/each}
        {/if}
      </div>
    {/each}
  </details>
{/snippet}

{#snippet item(group: LearnerGroup, number: number)}
  <div class="space-y-2 py-3 border-b border-base-300 last:border-b-0">
    <strong>{number ? number + '. ' : ''}{group.meaning}</strong>
    {#each group.usage as note}<p>{note}</p>{/each}
    {#each group.patterns ?? [] as pattern}
      <p class="russian text-primary" lang="ru">{pattern}</p>
    {/each}
    {#if group.section === 'main'}{@render examples(group)}{/if}
    {@render uses(group)}
  </div>
{/snippet}

<div class="space-y-3">
  {#each sections as section}
    {@const members = groups.filter((g) => (g.section ?? 'main') === section)}
    {#if references.includes(section)}
      <details class="border-t border-base-300 pt-2">
        <summary class="cursor-pointer font-semibold"
          >{headings[section]} · {members.reduce((n, g) => n + (g.uses?.length ?? 0), 0)}</summary
        >
        {#each members as group}
          {@render item(group, 0)}
        {/each}
      </details>
    {:else}
      <section>
        {#if headings[section]}<h4 class="font-semibold text-primary">{headings[section]}</h4>{/if}
        {#each members as group, i}
          {@render item(group, i + 1)}
        {/each}
      </section>
    {/if}
  {/each}
</div>
