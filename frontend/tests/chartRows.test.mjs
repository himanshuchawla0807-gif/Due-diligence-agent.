import assert from 'node:assert/strict';
import test from 'node:test';
import { chartRows, precedingChartRows } from '../src/components/CitationAwareChat/chartRows.ts';

test('empty cells cannot promote reference numbers into plotted data', () => {
  const table = '| Metric | Value | Evidence |\n| --- | ---: | --- |\n' +
    '| Refunds | | [CIT:5] |\n| **Total** | 12 [CIT:1] | [CIT:4] |\n| Count | 0 | |';
  assert.deepEqual(chartRows(table), [
    {name: 'Total', value: 12, original: '12'},
    {name: 'Count', value: 0, original: '0'},
  ]);
});

test('accounting negatives, escaped pipes and decimals survive optional outer pipes', () => {
  const table = 'Metric | Value\r\n--- | ---:\r\nNet \\| FY | ($1,200.50)\r\nChange | -2.5%';
  assert.deepEqual(chartRows(table).map(({name,value}) => [name,value]), [['Net | FY', -1200.5], ['Change', -2.5]]);
});

test('ranges, prose, malformed grouping and nonfinite values are skipped', () => {
  const values = ['1 to 3', 'FY2026', '1.2.3', '1,20', '(-1)', '9'.repeat(400)];
  assert.deepEqual(chartRows('Metric | Value\n--- | ---\n' + values.map(v => 'A | ' + v).join('\n')), []);
});

test('each chart uses its own table without mixing report sections', () => {
  const report = [
    '## Summary', '', '| Area | Count |', '| --- | ---: |', '| Legal | 1 |', '', '*Bar chart of findings*',
    '', '## Sources', '', '| File | Count |', '| --- | ---: |', '| Memo | 7 |', '', '*Pie chart of files*',
    '', 'No table here.', '', '*Line chart of sales*',
  ].join('\r\n');
  const rows = marker => precedingChartRows(report, report.indexOf(marker)).map(point => point.name);
  assert.deepEqual(rows('*Bar'), ['Legal']);
  assert.deepEqual(rows('*Pie'), ['Memo']);
  assert.deepEqual(rows('*Line'), []);
});
