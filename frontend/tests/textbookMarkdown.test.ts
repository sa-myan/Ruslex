import { describe, expect, it } from 'vitest';
import { renderTextbookMarkdown } from '../src/lib/textbookMarkdown';

describe('textbook Markdown', () => {
  it('keeps visible source characters on request while still escaping HTML', () => {
    const source = 'взбíтыми <div>';
    const html = renderTextbookMarkdown(source, {}, { взбíтыми: 'взби́тыми' }, true);
    expect(html).toContain('взбíтыми &lt;div&gt;');
  });

  it('renders exercise numbering, vocabulary tables and dialogue lines with their stress marks', () => {
    const html = renderTextbookMarkdown(
      [
        '## Урок',
        '',
        '7. Прочита́йте **диало́г**.',
        '8. Найди́те *глаго́л*.',
        '',
        '— Где ёж?',
        '— До́ма.',
        '',
        '| Сло́во | Перево́д |',
        '| --- | --- |',
        '| ёж | hedgehog |',
      ].join('\n'),
    );

    expect(html).toContain('<h2>Урок</h2>');
    expect(html).toContain('<ol start="7">');
    expect(html).toContain('<li>Прочита́йте <strong>диало́г</strong>.</li>');
    expect(html).toContain('<em>глаго́л</em>');
    expect(html).toContain('— Где ёж?<br>\n— До́ма.');
    expect(html).toContain('<table>');
    expect(html).toContain('<th>Сло́во</th>');
    expect(html).toContain('<td>ёж</td>');
  });

  it('typesets the OCR time notation and display equations while preserving code spans', () => {
    const html = renderTextbookMarkdown('В 8$^{00}$. `$x$`\n\n$$\nx^2\n$$');
    expect(html).toContain('<msup>');
    expect(html).toContain('<mn>00</mn>');
    expect(html).toContain('display="block"');
    expect(html).toContain('<code>$x$</code>');
  });

  it('shows a caption for an unserved OCR image and renders a web image normally', () => {
    const local = renderTextbookMarkdown('![**План** & <метка>](img-1.jpeg)');
    expect(local).toContain('Illustration unavailable · План &amp; &lt;метка&gt;');
    expect(local).not.toContain('<img');
    expect(renderTextbookMarkdown('![](img-2.jpeg)')).toContain(
      'Illustration unavailable · img-2.jpeg',
    );
    expect(renderTextbookMarkdown('![План](https://example.org/plan.png)')).toContain(
      '<img src="https://example.org/plan.png" alt="План"',
    );
  });

  it('treats source HTML as text and renders ordinary Markdown links', () => {
    const html = renderTextbookMarkdown(
      '<button>Текст</button> [словарь](https://example.org) [файл](file:///book)',
    );
    expect(html).toContain('&lt;button&gt;Текст&lt;/button&gt;');
    expect(html).toContain('<a href="https://example.org">словарь</a>');
    expect(html).not.toContain('href="file:');
  });
});

it('renders only a verified protected local attachment mapping', () => {
  const html = renderTextbookMarkdown('![Схема](images/diagram.png)', {
    'images/diagram.png': '/api/source-media/12',
  });
  expect(html).toContain('<img src="/api/source-media/12"');
  expect(html).toContain('loading="lazy"');
  expect(
    renderTextbookMarkdown('![x](img.png)', { 'img.png': 'javascript:alert(1)' }),
  ).not.toContain('<img');
});

it('repairs Russian stress in rendered OCR while keeping image keys and translations', () => {
  const html = renderTextbookMarkdown('**Водá** Антóн кoшка café ![a](водá.jpg)', {
    'водá.jpg': '/api/source-media/1',
  });
  expect(html).toContain('Вода́</strong> Анто́н кошка café');
  expect(html).toContain('src="/api/source-media/1"');
});

it('uses additional OCR readings only in visible words and preserves ambiguous text', () => {
  const html = renderTextbookMarkdown(
    '**Какiе** фúльмы? ключú ![x](фúльмы.jpg)',
    { 'фúльмы.jpg': '/api/source-media/2' },
    { Какiе: 'Какие', фúльмы: 'фи́льмы' },
  );
  expect(html).toContain('Какие</strong> фи́льмы? ключú');
  expect(html).toContain('src="/api/source-media/2"');
});

it('limits a contextual reading to the whole phrase in visible text', () => {
  const html = renderTextbookMarkdown(
    'Вот ключú. **ключú от кóмнаты**. сверхключú от кóмнаты. ключú от кóмнаты-студии.',
    {},
    { 'ключú от кóмнаты': 'ключи́ от ко́мнаты' },
  );
  expect(html).toContain('Вот ключú. <strong>ключи́ от ко́мнаты</strong>');
  expect(html).toContain('сверхключú от ко́мнаты. ключú от ко́мнаты-студии.');
});

it('reads wrapped OCR, lists and table cells without touching code or other occurrences', () => {
  const row = 'слýшать по слýшать | слýшал | по слýшал';
  const menu = 'салáт\n\nсыр\n\nмýсо';
  const city = 'знáет\nМосквý';
  const html = renderTextbookMarkdown(
    [
      city,
      'из Москвý',
      menu,
      '| A | B | C |\n|---|---|---|\n| ' + row + ' |',
      '~~~\n' + city + '\n~~~',
    ].join('\n\n'),
    {},
    {
      [city]: 'зна́ет\nМоскву́',
      [menu]: 'сала́т\n\nсыр\n\nмя́со',
      [row]: 'слу́шать по слу́шать | слу́шал | по слу́шал',
    },
  );
  expect(html).toContain('Москву́');
  expect(html).toContain('из Москвý');
  expect(html).toContain('<p>мя́со</p>');
  expect(html).toContain('<td>слу́шать по слу́шать</td>');
  expect(html).toContain('<td>по слу́шал</td>');
  expect(html).toContain('<code>' + city);
});

it('rejoins confirmed soft wraps in visible prose only', () => {
  const html = renderTextbookMarkdown(
    'Привёт! Он лю́-\nбит фут-\nбóл. Излю́-\nбит и лю́-\nбитый.\n\n~~~\nлю́-\nбит\n~~~',
    {},
    { Привёт: 'Приве́т', 'лю́-\nбит': 'лю́бит', 'фут-\nбóл': 'футбо́л' },
  );
  expect(html).toContain('Приве́т! Он лю́бит футбо́л.');
  expect(html).toContain('Излю́-<br>');
  expect(html).toContain('битый.');
  expect(html).toContain('<code>лю́-\nбит\n</code>');
});
