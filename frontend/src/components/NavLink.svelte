<script lang="ts">
  import { isPlainClick } from '../lib/navigation';
  import { currentPath, navigate } from '../lib/navigation';

  interface Props {
    href: string;
    title: string;
    onNavigate?: () => void;
    symbol?: string;
  }

  let { href, title, onNavigate = () => {}, symbol = '•' }: Props = $props();
</script>

<a
  {href}
  aria-current={$currentPath === href ? 'page' : undefined}
  class={`flex items-center gap-3 rounded-lg px-4 py-3 hover:bg-base-200 transition-colors ${$currentPath === href ? 'bg-primary/10 font-semibold' : ''}`}
  onclick={(event) => {
    if (!isPlainClick(event)) return;
    event.preventDefault();
    onNavigate();
    navigate(href);
  }}
>
  <span class="text-xl opacity-70">{symbol}</span>
  <span>{title}</span>
</a>
