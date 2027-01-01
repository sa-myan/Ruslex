import { describe, expect, it } from 'vitest';
import { resultRows, resultCsv } from '../src/lib/queryResults';

describe('query results', () => {
  it('filters Russian text, keeps NULL searchable and sorts without changing source rows', () => {
    const rows = [
      ['читать', 10],
      ['книга', 2],
      [null, 1],
    ];
    expect(resultRows(rows, 'ЧИТ', null, true)).toEqual([rows[0]]);
    expect(resultRows(rows, 'null', null, true)).toEqual([rows[2]]);
    expect(resultRows(rows, '', 1, true)).toEqual([rows[2], rows[1], rows[0]]);
    expect(rows[0][0]).toBe('читать');
  });
  it('exports displayed columns and rows with Russian text, quotes, newlines and formula protection', () => {
    const csv = resultCsv(
      ['word', 'word'],
      [
        ['книга', 'a"b\nc'],
        [null, ''],
        ['=SUM(1,2)', -12],
        ['  @test', '9223372036854775807'],
      ],
    );
    expect(csv).toBe(
      '\uFEFF"word","word"\r\n"книга","a""b\nc"\r\n"",""\r\n"\'=SUM(1,2)","-12"\r\n"\'  @test","9223372036854775807"\r\n',
    );
  });
});
