import MarkdownIt from 'markdown-it';
import katex from '@traptitech/markdown-it-katex';

// OCR often puts each speaker or exercise prompt on a separate line.
const markdown = new MarkdownIt({ html: false, breaks: true }).use(katex, {
  output: 'mathml',
  trust: false,
  throwOnError: false,
});

markdown.renderer.rules.table_open = () => '<div class="textbook-table"><table>\n';
markdown.renderer.rules.table_close = () => '</table></div>\n';

const renderImage = markdown.renderer.rules.image;
markdown.renderer.rules.image = (tokens, index, options, env, renderer) => {
  const image = tokens[index];
  const src = String(image.attrGet('src') ?? '');
  if (/^(?:https?:\/\/|\/\/|data:image\/)/i.test(src)) {
    image.attrSet('loading', 'lazy');
    image.attrSet('referrerpolicy', 'no-referrer');
    return renderImage(tokens, index, options, env, renderer);
  }

  // The importer stores the transcription, but its companion images have no web URL.
  const alt = renderer.renderInlineAsText(image.children ?? [], options, env) || src;
  const label = alt ? `Illustration unavailable · ${markdown.utils.escapeHtml(alt)}`
    : 'Illustration unavailable';
  return `<span class="textbook-illustration">${label}</span>`;
};

export function renderTextbookMarkdown(source: string): string {
  return markdown.render(source);
}
