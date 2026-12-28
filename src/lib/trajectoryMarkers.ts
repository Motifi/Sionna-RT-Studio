import * as THREE from 'three';
import type { TrajectoryMarker } from './trajectoryPlayback';

type SymbolKind = TrajectoryMarker['status'] | 'switch' | 'selected';

const style: Record<SymbolKind, [string, number]> = {
  pass: ['#147862', 7],
  weak: ['#d77900', 9],
  no_path: ['#bc2835', 12],
  switch: ['#6a35a3', 16],
  selected: ['#055bba', 24],
};

function symbol(kind: SymbolKind, points: THREE.Vector3[]) {
  const [color, size] = style[kind];
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 64;
  const context = canvas.getContext('2d')!;
  context.fillStyle = color;
  context.strokeStyle = 'white';
  context.lineWidth = 8;
  context.beginPath();
  if (kind === 'weak') {
    context.moveTo(32, 4);
    context.lineTo(60, 32);
    context.lineTo(32, 60);
    context.lineTo(4, 32);
    context.closePath();
  } else if (kind === 'no_path') {
    context.moveTo(13, 13);
    context.lineTo(51, 51);
    context.moveTo(13, 51);
    context.lineTo(51, 13);
  } else {
    context.arc(32, 32, kind === 'selected' ? 26 : 24, 0, 2 * Math.PI);
  }
  if (kind === 'pass' || kind === 'weak') {
    context.fill();
    context.stroke();
  } else {
    context.lineCap = 'round';
    context.lineWidth = kind === 'selected' ? 12 : 16;
    context.stroke();
    context.strokeStyle = color;
    context.lineWidth = kind === 'selected' ? 7 : 10;
    context.stroke();
  }
  const map = new THREE.CanvasTexture(canvas);
  map.colorSpace = THREE.SRGBColorSpace;
  const geometry = new THREE.BufferGeometry().setFromPoints(points);
  const material = new THREE.PointsMaterial({
    map, size, sizeAttenuation: false, transparent: true, depthTest: false, depthWrite: false, toneMapped: false,
  });
  const layer = new THREE.Points(geometry, material);
  layer.renderOrder = kind === 'selected' ? 25 : kind === 'switch' ? 24 : 23;
  return layer;
}

// A few point batches replace hundreds of world-scale spheres. Markers are a
// diagram overlay, so a sample inside a building can still be inspected.
export function drawTrajectoryMarkers(group: THREE.Group, markers: TrajectoryMarker[]) {
  for (const kind of ['pass', 'weak', 'no_path', 'switch'] as const) {
    const points = markers.filter(m => kind === 'switch' ? m.handover : m.status === kind).map(m => m.point);
    if (points.length) group.add(symbol(kind, points));
  }
  const cursor = symbol('selected', [new THREE.Vector3()]);
  group.add(cursor);
  return cursor;
}
