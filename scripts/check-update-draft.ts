import { test } from 'node:test';
import assert from 'node:assert/strict';
import { updateDraft } from '../src/lib/updateDraft';

type Entry = [string, unknown];
type Op = [id: string, value: unknown, capacity: number];

const cases: { name: string; initial: Entry[]; ops: Op[]; expected: Entry[]; same?: boolean }[] = [
  { name: 'update: moves an existing key to the end',
    initial: [['a', 1], ['b', 2], ['c', 3]],
    ops: [['b', 20, 3]],
    expected: [['a', 1], ['c', 3], ['b', 20]] },
  { name: 'update: a new key evicts only the oldest entry',
    initial: [['a', 1], ['b', 2], ['c', 3]],
    ops: [['d', 4, 3]],
    expected: [['b', 2], ['c', 3], ['d', 4]] },
  { name: 'adjacent keys: consecutive updates keep last-edit order',
    initial: [['a', 1], ['b', 2], ['c', 3]],
    ops: [['b', 20, 3], ['a', 10, 3]],
    expected: [['c', 3], ['b', 20], ['a', 10]] },
  { name: 'reset and re-add moves the key to the end',
    initial: [['a', 1], ['b', 2], ['c', 3]],
    ops: [['b', null, 3], ['b', 4, 3]],
    expected: [['a', 1], ['c', 3], ['b', 4]] },
  { name: 'shrink: enforces the smaller capacity after the update',
    initial: [['a', 1], ['b', 2], ['c', 3], ['d', 4]],
    ops: [['c', 30, 2]],
    expected: [['d', 4], ['c', 30]] },
  { name: '__proto__ is an ordinary id',
    initial: [['__proto__', 1], ['constructor', 2], ['toString', 3]],
    ops: [['__proto__', 10, 2]],
    expected: [['toString', 3], ['__proto__', 10]] },
  { name: 'no-op: removing a missing key changes nothing',
    initial: [['a', 1], ['b', 2]],
    ops: [['missing', null, 2]],
    expected: [['a', 1], ['b', 2]], same: true },
];

for (const { name, initial, ops, expected, same } of cases) {
  test(name, () => {
    const base = new Map(initial);
    let draft: ReadonlyMap<string, unknown> = base;
    for (const [id, value, capacity] of ops) {
      const input = draft;
      const snapshot = [...input];
      draft = updateDraft(input, id, value, capacity);
      assert.deepEqual([...input], snapshot);
    }
    assert.deepEqual([...draft], expected);
    if (same) assert.equal(draft, base);
  });
}

test('invalid capacity throws RangeError and leaves input intact', () => {
  const base = new Map([['a', 1]]);
  for (const capacity of [0, -1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => updateDraft(base, 'a', 2, capacity), RangeError);
    assert.throws(() => updateDraft(base, 'missing', null, capacity), RangeError);
    assert.deepEqual([...base], [['a', 1]]);
  }
});

test('accepts Number.MAX_SAFE_INTEGER and stores values by reference', () => {
  const value = { n: 1 };
  assert.equal(updateDraft(new Map<string, { n: number }>(), 'k', value, Number.MAX_SAFE_INTEGER).get('k'), value);
});
