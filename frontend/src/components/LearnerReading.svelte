<script lang="ts">
  import type { LearnerGroup, UsageItem } from '../lib/types';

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
    terms: 'Technical terms',
    government: 'Government',
    frames: 'Constructions',
    collocations: 'Collocations',
  };
  const references = ['verbs', 'nominals', 'expressions', 'terms'];
  const preposition = $derived(
    groups.some((g) => !['main', 'expressions', 'terms'].includes(g.section ?? 'main')),
  );
  const abbreviation = $derived(groups[0]?.abbreviation);
  const allItems = $derived(groups.flatMap((g) => g.items ?? []));
  function unique(items: UsageItem[]) {
    return [...new Map(items.map((item) => [item.text, item])).values()];
  }
  const sections = $derived(Array.from(new Set(groups.map((g) => g.section ?? 'main'))));
</script>

{#snippet phrase(item: UsageItem)}
  <p class="russian" lang="ru">
    {#if item.target}
      <a class="link link-primary" href={'/word/' + item.target}>{item.text} ↗</a>
    {:else}
      {item.text}
    {/if}
    {#if preview}<span class="text-xs opacity-60" lang="en"> · Use {item.use}</span>{/if}
  </p>
{/snippet}

{#snippet classified(items: UsageItem[], compact: boolean)}
  {#each ['government', 'frames', 'verbs', 'nominals', 'terms', 'expressions', 'collocations'] as kind}
    {@const subset = unique(items.filter((p) => p.kind === kind))}
    {#if subset.length}
      {#if compact || subset.length > 3}
        <details class="text-sm pt-1">
          <summary class="cursor-pointer font-medium">{headings[kind]} · {subset.length}</summary>
          {#each subset as p}{@render phrase(p)}{/each}
        </details>
      {:else}
        <div class="text-sm">
          <p class="font-medium opacity-75">{headings[kind]}</p>
          {#each subset as p}{@render phrase(p)}{/each}
        </div>
      {/if}
    {/if}
  {/each}
{/snippet}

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
          {@const item = group.items?.find((p) => p.use === use.number && p.text === pattern)}
          {#if item?.target}
            <a class="link link-primary block russian" lang="ru" href={'/word/' + item.target}
              >{pattern} ↗</a
            >
          {:else}
            <p class="russian" lang="ru">{pattern}</p>
          {/if}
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
    {#if group.government?.length}
      <div class="text-sm">
        <p class="font-medium opacity-75">Government</p>
        {#each group.government as frame}<p class="russian" lang="ru">{frame}</p>{/each}
      </div>
    {/if}
    {#if group.items?.length && !preposition}
      {#each unique(group.items.filter((p) => p.kind === group.section)) as p}
        {@render phrase(p)}
      {/each}
      {@render classified(
        group.items.filter((p) => p.kind !== group.section && !group.government?.includes(p.text)),
        false,
      )}
    {:else}
      {#each group.patterns ?? [] as pattern}
        {@const selected = group.items?.find((p) => p.text === pattern)}
        {#if selected && selected.kind === 'frames'}
          {@render phrase(selected)}
        {:else if !selected}
          <p class="russian text-primary" lang="ru">{pattern}</p>
        {/if}
      {/each}
    {/if}
    {#if group.section === 'main'}{@render examples(group)}{/if}
    {@render uses(group)}
  </div>
{/snippet}

<div class="space-y-3">
  {#if abbreviation}
    <div class="space-y-1">
      {#if abbreviation.expansion}
        {#if abbreviation.target}<a
            class="link link-primary russian"
            lang="ru"
            href={'/word/' + abbreviation.target}>{abbreviation.expansion} ↗</a
          >
        {:else}<strong lang="ru" class="russian">{abbreviation.expansion}</strong>{/if}
      {/if}
      <p class="text-sm opacity-75">
        {[abbreviation.gender, abbreviation.declension].filter(Boolean).join(' · ')}
      </p>
    </div>
  {/if}
  {#each sections as section}
    {@const members = groups.filter((g) => (g.section ?? 'main') === section)}
    {#if references.includes(section)}
      <details class="border-t border-base-300 pt-2" open={!preposition && members.length <= 3}>
        <summary class="cursor-pointer font-semibold"
          >{headings[section]}{preposition && allItems.length ? ' · uses' : ''} · {members.reduce(
            (n, g) => n + (g.uses?.length ?? 0),
            0,
          )}</summary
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
  {#if preposition && allItems.length}
    <div class="border-t border-base-300 pt-2">
      <h4 class="font-semibold">Patterns by type</h4>
      {@render classified(allItems, true)}
    </div>
  {/if}
</div>
