import assert from 'node:assert/strict';
import { test } from 'node:test';
import { layoutDeviceLabels } from '../src/lib/deviceLabels';

const overlaps = (a: { x: number; y: number; width: number }, b: typeof a) =>
  Math.abs(a.x - b.x) < (a.width + b.width) / 2 && Math.abs(a.y - b.y) < 22;

test('screen-space AP and UE captions stay separate as the UE passes the AP', () => {
  const poses = [{ x: 593, y: 525, width: 82, active: true }, { x: 592, y: 542, width: 96, active: true }];
  const [a, b] = layoutDeviceLabels(poses, 960, 740);
  assert.ok(a && b);
  assert.equal(overlaps(a, b), false);
  assert.ok(a.y < poses[0].y && b.y > poses[1].y);
});

test('avoid covering the phase center and keep labels in the visible viewport', () => {
  const anchors = [{ x: 4, y: 6, width: 108, active: true }, { x: 310, y: 192, width: 92, active: true }];
  const labels = layoutDeviceLabels(anchors, 320, 200);
  for (const [i, label] of labels.entries()) {
    assert.ok(label);
    assert.ok(label.x - label.width / 2 >= 0 && label.x + label.width / 2 <= 320);
    assert.ok(label.y - 11 >= 0 && label.y + 11 <= 200);
    assert.ok(Math.abs(label.y - anchors[i].y) > 20);
  }
});

test('priority labels remain visible in dense deployments and hidden labels do not overlap', () => {
  const anchors = Array.from({ length: 20 }, (_, i) => ({ x: 153, y: 124, width: 103, active: i > 17 }));
  const placed = layoutDeviceLabels(anchors, 300, 240);
  assert.ok(placed[18] && placed[19]);
  for (const [i, a] of placed.entries()) {
    if (a) assert.ok(placed.slice(i + 1).every(b => !b || !overlaps(a, b)));
  }
  assert.deepEqual(layoutDeviceLabels([], 0, 0), []);
  assert.deepEqual(layoutDeviceLabels([{ ...anchors[0], x: -10 }], 320, 200), [null]);
});
