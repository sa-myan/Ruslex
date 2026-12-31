import { applyReadingPhrases, russianReading } from './evidence';
import MarkdownIt from 'markdown-it';
import katex from '@traptitech/markdown-it-katex';

// OCR often puts each speaker or exercise prompt on a separate line.
const markdown = new MarkdownIt({ html: false, breaks: true }).use(katex, {
  output: 'mathml',
  trust: false,
  throwOnError: false,
});

// Correct only visible text, keeping Markdown destinations and media keys intact.
markdown.renderer.rules.text = (tokens, index, _options, env) => {
  if (env?.verbatim) return markdown.utils.escapeHtml(tokens[index].content);
  const { spellings } = env as { spellings?: Record<string, string> };
  return markdown.utils.escapeHtml(russianReading(tokens[index].content, true, spellings));
};

markdown.renderer.rules.table_open = () => '<div class="textbook-table"><table>\n';
markdown.renderer.rules.table_close = () => '</table></div>\n';

const renderImage = markdown.renderer.rules.image;
markdown.renderer.rules.image = (tokens, index, options, env, renderer) => {
  const image = tokens[index];
  const src = String(image.attrGet('src') ?? '');
  let decoded = src;
  try {
    decoded = decodeURIComponent(src);
  } catch {
    /* Invalid source URLs remain unavailable. */
  }
  const images = (env as { images?: Record<string, string> } | undefined)?.images;
  const local = images?.[src] ?? images?.[decoded];
  if (typeof local === 'string' && /^\/api\/source-media\/\d+$/.test(local)) {
    image.attrSet('src', local);
    image.attrSet('loading', 'lazy');
    return renderImage(tokens, index, options, env, renderer);
  }
  if (/^(?:https?:\/\/|\/\/|data:image\/)/i.test(src)) {
    image.attrSet('loading', 'lazy');
    image.attrSet('referrerpolicy', 'no-referrer');
    return renderImage(tokens, index, options, env, renderer);
  }

  // The importer stores the transcription, but its companion images have no web URL.
  const alt = renderer.renderInlineAsText(image.children ?? [], options, env) || src;
  const label = alt
    ? `Illustration unavailable · ${markdown.utils.escapeHtml(alt)}`
    : 'Illustration unavailable';
  return `<span class="textbook-illustration">${label}</span>`;
};

export function renderTextbookMarkdown(
  source: string,
  images: Record<string, string> = {},
  spellings: Record<string, string> = {},
  verbatim = false,
): string {
  if (verbatim) return markdown.render(source, { images, verbatim });
  const env = { images, spellings };
  const tokens = markdown.parse(source, env);
  // Line breaks, paragraphs and table cells split phrases across text nodes.
  // Use a parallel parse for these rare cases. Only copy visible text back,
  // preserving the original links, code, math, media and Markdown structure.
  const split = Object.fromEntries(
    Object.entries(spellings).filter(
      ([phrase, reading]) => /[\r\n|]/u.test(phrase) && /[\r\n|]/u.test(reading),
    ),
  );
  const suggestion = applyReadingPhrases(source, split);
  if (suggestion !== source) {
    const preview = markdown.parse(suggestion, {});
    if (preview.length === tokens.length && tokens.every((t, i) => t.type === preview[i].type)) {
      tokens.forEach((block, i) => {
        const original = block.children;
        const proposed = preview[i].children;
        if (
          !original ||
          !proposed ||
          original.length !== proposed.length ||
          !original.every((t, j) => t.type === proposed[j].type)
        )
          return;
        original.forEach((node, j) => {
          if (node.type === 'text') node.content = proposed[j].content;
        });
      });
    }
  }
  // A repaired wrap removes one soft break. Match only the visible words
  // touching that break, never a link destination, code block or other cell.
  const joins = Object.entries(spellings).filter(
    ([phrase, reading]) => /[-\u00ad][ \t]*\r?\n/u.test(phrase) && !/\s/u.test(reading),
  );
  for (const [phrase, reading] of joins) {
    const [left, right] = phrase.split(/[ \t]*\r?\n[ \t]*/u);
    for (const block of tokens) {
      const nodes = block.children ?? [];
      for (let j = 1; j < nodes.length - 1; j++) {
        const a = nodes[j - 1],
          b = nodes[j + 1];
        if (
          nodes[j].type !== 'softbreak' ||
          a.type !== 'text' ||
          b.type !== 'text' ||
          !a.content.endsWith(left) ||
          !b.content.startsWith(right)
        )
          continue;
        const before = a.content.slice(0, -left.length),
          after = b.content.slice(right.length);
        if (/[\p{L}\p{N}\p{M}_‑-]$/u.test(before) || /^[\p{L}\p{N}\p{M}_‑-]/u.test(after)) continue;
        a.content = before + reading;
        b.content = after;
        nodes.splice(j, 1);
      }
    }
  }
  return markdown.renderer.render(tokens, markdown.options, env);
}
