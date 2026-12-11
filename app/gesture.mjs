export const POINTING_HOLD_SECONDS = 1;

// Compare distances and angles in image pixels so portrait and wide cameras
// use the same tolerance. Compare to the first pose to reject a slow sweep.
export class StablePointing {
  reset() { this.anchor = null; this.frames = 0; }

  observe(pointer, timestamp, width, height) {
    if (!pointer) { this.reset(); return { locked: false, progress: 0 }; }
    const position = pointer.tip;
    const angle = Math.atan2(pointer.direction.y * height, pointer.direction.x * width);
    const anchor = this.anchor;
    const moved = anchor && Math.hypot((position.x - anchor.x) * width, (position.y - anchor.y) * height)
      > 0.035 * Math.hypot(width, height);
    if (!anchor || moved || anchor.side !== pointer.handedness || Math.cos(angle - anchor.angle) < Math.cos(Math.PI / 12)
      || timestamp <= this.last || timestamp - this.last > 1200 || width !== anchor.width || height !== anchor.height) {
      this.anchor = { x: position.x, y: position.y, angle, side: pointer.handedness, start: timestamp, width, height };
      this.frames = 0;
    }
    this.last = timestamp;
    this.frames++;
    const progress = Math.min(1, (timestamp - this.anchor.start) / (POINTING_HOLD_SECONDS * 1000), this.frames / 3);
    return { locked: progress >= 1, progress };
  }
}

const chains = [[0, 1, 2, 3, 4], [0, 5, 6, 7, 8], [5, 9, 10, 11, 12],
  [9, 13, 14, 15, 16], [13, 17, 18, 19, 20], [17, 0]];

export function drawGesture(overlay, frame, width, height) {
  if (overlay.width !== width || overlay.height !== height) {
    overlay.width = width;
    overlay.height = height;
  }
  const ctx = overlay.getContext("2d");
  ctx.clearRect(0, 0, width, height);
  const stroke = Math.max(2, Math.min(width, height) / 160);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.lineWidth = stroke;
  for (const { landmarks } of frame.hands) {
    ctx.strokeStyle = "#83dfbb";
    for (const chain of chains) {
      ctx.beginPath();
      chain.forEach((i, j) => {
        const p = landmarks[i];
        if (j) ctx.lineTo(p.x * width, p.y * height); else ctx.moveTo(p.x * width, p.y * height);
      });
      ctx.stroke();
    }
    landmarks.forEach((p, i) => {
      ctx.fillStyle = i === 8 ? "#ffde78" : "#edfceb";
      ctx.beginPath();
      ctx.arc(p.x * width, p.y * height, stroke * (i === 8 ? 2.2 : 1), 0, 2 * Math.PI);
      ctx.fill();
    });
  }
  const pointer = frame.pointer;
  if (pointer) {
    ctx.strokeStyle = "#ffde78";
    ctx.setLineDash([stroke * 2, stroke * 1.5]);
    ctx.beginPath();
    ctx.moveTo(pointer.tip.x * width, pointer.tip.y * height);
    ctx.lineTo((pointer.tip.x + pointer.direction.x * .12) * width, (pointer.tip.y + pointer.direction.y * .12) * height);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  overlay.hidden = !frame.hands.length;
}
