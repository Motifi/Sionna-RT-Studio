import { Matrix4, Vector2, Vector3, type PerspectiveCamera, type Sprite, type WebGLRenderer } from 'three';

const labelHeight = 22;
interface Box { x: number; y: number; width: number }
interface Anchor extends Box { active: boolean }

export function layoutDeviceLabels(anchors: Anchor[], width: number, height: number) {
  const labels = Array<Box | null>(anchors.length).fill(null);
  const priority = anchors.map((a, index) => ({ ...a, index })).sort((a, b) => Number(b.active) - Number(a.active));
  for (const a of priority) {
    if (a.x < 0 || a.y < 0 || a.x > width || a.y > height || a.width + 8 > width) continue;
    const padding = a.width / 2 + 4;
    const x = Math.min(width - padding, Math.max(padding, a.x));
    // Stay close to the antenna. Hide lower-priority captions when every
    // nearby slot is occupied rather than drawing them over another device.
    for (const offset of [-26, 26, -52, 52, -78, 78]) {
      const y = a.y + offset;
      if (y < 14 || y > height - 14) continue;
      if (labels.some(b => b && Math.abs(b.x - x) < (a.width + b.width) / 2 + 4 && Math.abs(b.y - y) < labelHeight + 3)) continue;
      if (anchors.some(b => Math.abs(b.x - x) < padding && Math.abs(b.y - y) < 15)) continue;
      labels[a.index] = { x, y, width: a.width };
      break;
    }
  }
  return labels;
}

/** Keep sprites in WebGL so the built-in PNG capture includes the same captions. */
export function createDeviceLabelLayout() {
  const entries: { label: Sprite; active: boolean; width: number }[] = [];
  const previous = new Matrix4(), projection = new Matrix4(), position = new Vector3();
  const viewport = new Vector2();
  let dirty = true;
  return {
    clear() { entries.length = 0; dirty = true; },
    invalidate() { dirty = true; },
    add(label: Sprite, active: boolean, aspect: number) {
      entries.push({ label, active, width: aspect * labelHeight });
      dirty = true;
    },
    update(camera: PerspectiveCamera, renderer: WebGLRenderer) {
      if (!entries.length) return;
      camera.updateMatrixWorld();
      projection.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
      if (!dirty && previous.equals(projection)) return;
      renderer.getSize(viewport);
      if (!viewport.x || !viewport.y) return;
      previous.copy(projection);
      dirty = false;
      const anchors = entries.map(({ label, active, width }) => {
        label.getWorldPosition(position).applyMatrix4(projection);
        return { active, width, x: Math.abs(position.z) <= 1 ? (position.x + 1) * viewport.x / 2 : -1,
          y: (1 - position.y) * viewport.y / 2 };
      });
      const labels = layoutDeviceLabels(anchors, viewport.x, viewport.y);
      const scale = 2 / (viewport.y * camera.projectionMatrix.elements[5]);
      entries.forEach(({ label }, index) => {
        const box = labels[index];
        label.visible = !!box;
        if (!box) return;
        label.scale.set(box.width * scale, labelHeight * scale, 1);
        label.center.set(0.5 - (box.x - anchors[index].x) / box.width, 0.5 + (box.y - anchors[index].y) / labelHeight);
      });
    },
  };
}
