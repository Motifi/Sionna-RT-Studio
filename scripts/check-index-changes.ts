import { test } from 'node:test';
import assert from 'node:assert/strict';
import { indexChanges } from '../src/lib/indexChanges';

type Item = { from: string; to: string; tag: string };
type CellExpectation = { count: number; single: Item | null };
type RowExpectation = { from: string; to: string; cells: readonly CellExpectation[] };

type TableCase = {
  name: string;
  groups: readonly (readonly Item[])[];
  expected: readonly RowExpectation[];
  after?: () => void;
};

const item = (tag: string, from: string, to: string): Item => ({ from, to, tag });
const cell = (count: number, single: Item | null = null): CellExpectation => ({ count, single });

function assertCase(tc: TableCase) {
  const inputSnapshot = tc.groups.map((group) => group.map((change) => ({ ...change })));
  const prototypeSnapshot = Object.getOwnPropertyDescriptors(Object.prototype);
  const actual = indexChanges(tc.groups);

  assert.deepStrictEqual(actual, tc.expected);
  assert.deepStrictEqual(tc.groups, inputSnapshot);
  assert.deepStrictEqual(
    Object.getOwnPropertyDescriptors(Object.prototype),
    prototypeSnapshot,
  );

  for (const [rowIndex, expectedRow] of tc.expected.entries()) {
    const actualRow = actual[rowIndex];
    assert.ok(actualRow, `${tc.name}: missing result row ${rowIndex}`);
    for (const [cellIndex, expectedCell] of expectedRow.cells.entries()) {
      const actualCell = actualRow.cells[cellIndex];
      assert.ok(actualCell, `${tc.name}: missing cell ${rowIndex}/${cellIndex}`);
      assert.strictEqual(
        actualCell.single,
        expectedCell.single,
        `${tc.name}: cell ${rowIndex}/${cellIndex} must keep the original object reference`,
      );
    }
  }

  tc.after?.();
  return actual;
}

const cases: TableCase[] = [
  { name: 'empty outer list', groups: [], expected: [] },
  { name: 'only empty groups', groups: [[], [], []], expected: [] },
];

const m1 = item('m1', 'A', 'B');
const m2 = item('m2', 'C', 'A');
const m3 = item('m3', 'B', 'A');
const m4 = item('m4', 'A', 'B');
const m5 = item('m5', 'A', 'A');
const m6 = item('m6', 'C', 'A');
const m7 = item('m7', 'B', 'A');
const m8 = item('m8', 'A', 'A');
const m9 = item('m9', 'A', 'B');
const m10 = item('m10', 'D', 'A');
const m11 = item('m11', 'A', 'B');
const m12 = item('m12', 'A', 'B');
const m13 = item('m13', 'A', 'B');

cases.push({
  name: 'multi-group scan order, counts, reverse directions, self-loops and duplicates',
  groups: [
    [m1, m2, m3, m4, m5],
    [m6, m7, m8, m9],
    [],
    [m10, m11, m12, m13],
  ],
  expected: [
    { from: 'A', to: 'B', cells: [cell(2), cell(1, m9), cell(0), cell(3)] },
    { from: 'C', to: 'A', cells: [cell(1, m2), cell(1, m6), cell(0), cell(0)] },
    { from: 'B', to: 'A', cells: [cell(1, m3), cell(1, m7), cell(0), cell(0)] },
    { from: 'A', to: 'A', cells: [cell(1, m5), cell(1, m8), cell(0), cell(0)] },
    { from: 'D', to: 'A', cells: [cell(0), cell(0), cell(0), cell(1, m10)] },
  ],
});

for (const tc of cases) {
  test(tc.name, () => {
    assertCase(tc);
  });
}

test('frozen input is unchanged, singleton cells keep identity, and calls do not share output', () => {
  const first: Item = Object.freeze({ from: 'x', to: 'y', tag: 'first' });
  const second: Item = Object.freeze({ from: 'x', to: 'y', tag: 'second' });
  const solo: Item = Object.freeze({ from: 'p', to: 'q', tag: 'solo' });
  const third: Item = Object.freeze({ from: 'x', to: 'y', tag: 'third' });
  const back: Item = Object.freeze({ from: 'y', to: 'x', tag: 'back' });

  const group0: readonly Item[] = Object.freeze([first, second, solo]);
  const group1: readonly Item[] = Object.freeze([third, back]);
  const group2: readonly Item[] = Object.freeze([]);
  const groups: readonly (readonly Item[])[] = Object.freeze([group0, group1, group2]);

  const result = assertCase({
    name: 'frozen input',
    groups,
    expected: [
      { from: 'x', to: 'y', cells: [cell(2), cell(1, third), cell(0)] },
      { from: 'p', to: 'q', cells: [cell(1, solo), cell(0), cell(0)] },
      { from: 'y', to: 'x', cells: [cell(0), cell(1, back), cell(0)] },
    ],
    after: () => {
      assert.ok(Object.isFrozen(groups));
      for (const group of groups) {
        assert.ok(Object.isFrozen(group));
        for (const change of group) assert.ok(Object.isFrozen(change));
      }
    },
  });

  const [xy, pq, yx] = result;
  assert.ok(xy);
  assert.ok(pq);
  assert.ok(yx);
  assert.strictEqual(xy.cells[0]?.single, null);
  assert.strictEqual(xy.cells[1]?.single, third);
  assert.strictEqual(xy.cells[2]?.single, null);
  assert.strictEqual(pq.cells[0]?.single, solo);
  assert.strictEqual(yx.cells[1]?.single, back);

  const again = indexChanges(groups);
  assert.deepStrictEqual(again, result);
  assert.notStrictEqual(again, result);
  assert.notStrictEqual(again[0], result[0]);
  assert.notStrictEqual(again[0]?.cells, result[0]?.cells);
  assert.strictEqual(again[0]?.cells[1]?.single, third);
});

test('strings containing separators, controls, Unicode and prototype names remain distinct', () => {
  const values = [
    ['a|b', 'c'], ['a', 'b|c'], ['a:b', 'c'], ['a', 'b:c'], ['ab', 'c'], ['a', 'bc'],
    ['', 'x'], ['x', ''], ['', ''], ['é', 'e\u0301'], ['e\u0301', 'é'], ['😀', '中文'],
    ['a\u0000b', 'c'], ['a', 'b\u0000c'], ['a\nb', 'c'], ['a', 'b\nc'],
    ['__proto__', 'polluted'], ['constructor', 'prototype'], ['toString', 'hasOwnProperty'],
  ].map(([from, to], i) => item(String(i), from, to));
  assertCase({ name: 'unrestricted pair keys', groups: [values, [...values].reverse()],
    expected: values.map(value => ({ from: value.from, to: value.to, cells: [cell(1, value), cell(1, value)] })) });
});
