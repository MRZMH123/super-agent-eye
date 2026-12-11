const clamp01 = (n) => Math.max(0, Math.min(1, n));
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
const distance2D = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const finitePoint = (p) => p && Number.isFinite(p.x) && Number.isFinite(p.y);
const validHand = (points) => points?.length === 21 && points.every(p => finitePoint(p) && Number.isFinite(p.z));

// Estimate extension from PIP/DIP joint alignment and how far the tip reaches
// beyond the PIP away from the wrist. World landmarks have equal units on all axes.
function fingerExtension(points, start) {
  const [mcp, pip, dip, tip] = points.slice(start, start + 4);
  const a = distance(mcp, pip), b = distance(pip, dip), c = distance(dip, tip);
  if (Math.min(a, b, c) < 1e-6) return 0;
  const cosineAtPip = (distance(mcp, dip) ** 2 - a * a - b * b) / (2 * a * b);
  const cosineAtDip = (distance(pip, tip) ** 2 - b * b - c * c) / (2 * b * c);
  const alignment = clamp01((Math.min(cosineAtPip, cosineAtDip) - 0.15) / 0.7);
  const reach = (distance(points[0], tip) - distance(points[0], pip)) / (b + c);
  return Math.min(alignment, clamp01((reach + 0.05) / 0.7));
}

function pointingGesture(landmarks, world, handedness, aspect) {
  // MediaPipe normalized z has approximately the same scale as x.
  const points = validHand(world) ? world : landmarks.map(p => ({ ...p, y: p.y / aspect }));
  const index = fingerExtension(points, 5);
  if (index < 0.6) return null;
  const middle = fingerExtension(points, 9);
  const ring = fingerExtension(points, 13);
  const little = fingerExtension(points, 17);
  if (middle > 0.55 || (ring + little) / 2 > 0.6) return null;

  const origin = { x: landmarks[6].x, y: landmarks[6].y };
  const tip = { x: landmarks[8].x, y: landmarks[8].y };
  if (tip.x < 0 || tip.x > 1 || tip.y < 0 || tip.y > 1) return null;
  const dx = tip.x - origin.x, dy = tip.y - origin.y;
  const wrist = landmarks[0], knuckle = landmarks[9];
  const palmSize = Math.hypot(knuckle.x - wrist.x, (knuckle.y - wrist.y) / aspect);
  // A finger pointing straight at the lens can have no reliable 2D direction.
  if (Math.hypot(dx, dy / aspect) < Math.max(1e-5, palmSize * 0.12)) return null;

  const magnitude = Math.hypot(dx, dy);
  const score = 0.8 * index + 0.2 * (1 - (middle + ring + little) / 3);
  return { handedness, origin, tip, direction: { x: dx / magnitude, y: dy / magnitude }, score };
}

function selectPointer(hands, previous) {
  const pointers = hands.map(hand => hand.pointer).filter(Boolean);
  pointers.sort((a, b) => b.score - a.score || a.tip.x - b.tip.x || a.tip.y - b.tip.y);
  if (!previous || pointers.length < 2) return pointers[0] ?? null;

  // Keep the active hand across small score fluctuations and reordered detections.
  const nearby = pointers.filter(p => p.handedness === previous.handedness
    && pointers[0].score - p.score <= 0.08 && distance2D(p.tip, previous.tip) <= 0.2);
  nearby.sort((a, b) => distance2D(a.tip, previous.tip) - distance2D(b.tip, previous.tip));
  return nearby[0] ?? pointers[0];
}

export function interpretFrame(result, timestampMs, width, height, previous = null) {
  const hands = [];
  const classifications = result.handedness ?? result.handednesses;
  for (const [i, detected] of result.landmarks.entries()) {
    if (!validHand(detected)) continue;
    const landmarks = detected.map(({ x, y, z }) => ({ x, y, z }));
    const category = classifications?.[i]?.[0];
    const label = category?.categoryName;
    const handedness = label === "Left" || label === "Right" ? label : "Unknown";
    const handednessScore = Number.isFinite(category?.score) ? clamp01(category.score) : 0;
    const pointer = pointingGesture(landmarks, result.worldLandmarks?.[i], handedness, width / height);
    hands.push({ handedness, handednessScore, landmarks, pointer });
  }
  return { timestampMs, hands, pointer: selectPointer(hands, previous) };
}

// Intersect the finite tip-to-forward ray with both slabs of the rectangle.
function entryDistance(tip, direction, target, limit) {
  let entry = 0, exit = limit;
  for (const [axis, size] of [["x", "width"], ["y", "height"]]) {
    const lo = target[axis] - tip[axis], hi = lo + target[size];
    if (Math.abs(direction[axis]) < 1e-10) {
      if (lo > 0 || hi < 0) return Infinity;
    } else {
      const a = lo / direction[axis], b = hi / direction[axis];
      entry = Math.max(entry, Math.min(a, b));
      exit = Math.min(exit, Math.max(a, b));
      if (entry > exit) return Infinity;
    }
  }
  return entry;
}

/**
 * Match normalized, unmirrored camera-space boxes. Prefer the tip, then the
 * nearest forward ray hit. Smaller nested boxes win ties, then caller order.
 * Set maxRayDistance to 0 for fingertip-only selection.
 */
export function matchTargets(pointer, targets, { maxRayDistance = 0.25 } = {}) {
  if (!Number.isFinite(maxRayDistance) || maxRayDistance < 0) {
    throw new RangeError("maxRayDistance must be finite and non-negative.");
  }
  if (!pointer) return null;
  const { tip, direction } = pointer;
  if (!finitePoint(tip) || !finitePoint(direction)) return null;
  let best = null, bestArea = Infinity;
  for (const target of targets) {
    if (!finitePoint(target) || !(Number.isFinite(target.width) && target.width > 0)
      || !(Number.isFinite(target.height) && target.height > 0)) continue;
    const distance = entryDistance(tip, direction, target, maxRayDistance);
    if (!Number.isFinite(distance)) continue;
    const area = target.width * target.height;
    if (!best || distance < best.distance || (distance === best.distance && area < bestArea)) {
      best = { id: target.id, target, method: distance === 0 ? "tip" : "ray", distance };
      bestArea = area;
    }
  }
  return best;
}
