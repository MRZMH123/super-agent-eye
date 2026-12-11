// Target boxes use the same unmirrored image coordinates as the SDK.
export const targets = [
  { id: "A", x: 0.64, y: 0.18, width: 0.27, height: 0.29 },
  { id: "B", x: 0.09, y: 0.18, width: 0.27, height: 0.29 },
];

const paths = [
  [0, 1, 2, 3, 4], [0, 5, 6, 7, 8], [5, 9, 10, 11, 12],
  [9, 13, 14, 15, 16], [13, 17, 18, 19, 20], [17, 0],
];

export function drawFrame(canvas, video, frame, match) {
  const ctx = canvas.getContext("2d");
  const { width, height } = canvas.getBoundingClientRect();
  const frameWidth = video.videoWidth ?? video.width;
  const frameHeight = video.videoHeight ?? video.height;
  if (!width || !height || !frameWidth || !frameHeight) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const pixelsX = Math.round(width * dpr);
  const pixelsY = Math.round(height * dpr);
  if (canvas.width !== pixelsX || canvas.height !== pixelsY) {
    canvas.width = pixelsX;
    canvas.height = pixelsY;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  // Match object-fit: contain and the mirrored video, including any letterbox.
  const scale = Math.min(width / frameWidth, height / frameHeight);
  const imageWidth = frameWidth * scale;
  const imageHeight = frameHeight * scale;
  const left = (width - imageWidth) / 2;
  const top = (height - imageHeight) / 2;
  const x = (v) => left + (1 - v) * imageWidth;
  const y = (v) => top + v * imageHeight;
  ctx.save();
  ctx.beginPath();
  ctx.rect(left, top, imageWidth, imageHeight);
  ctx.clip();
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.font = "bold 15px Consolas, monospace";

  for (const target of targets) {
    const selected = match?.id === target.id;
    const px = x(target.x + target.width);
    const py = y(target.y);
    const w = target.width * imageWidth;
    const h = target.height * imageHeight;
    ctx.fillStyle = selected ? "rgba(113,255,176,.25)" : "rgba(15,38,30,.2)";
    ctx.fillRect(px, py, w, h);
    ctx.strokeStyle = selected ? "#87ffc1" : "#f2f7f4";
    ctx.lineWidth = selected ? 3 : 1.5;
    ctx.setLineDash(selected ? [] : [5, 4]);
    ctx.strokeRect(px, py, w, h);
    ctx.setLineDash([]);
    ctx.fillStyle = selected ? "#87ffc1" : "#e5f0e8";
    ctx.fillRect(px, py, 24, 22);
    ctx.fillStyle = "#16382b";
    ctx.fillText(target.id, px + 7, py + 16);
  }

  for (const hand of frame.hands) {
    const points = hand.landmarks;
    ctx.strokeStyle = "#d3f7e8";
    ctx.lineWidth = 2;
    for (const path of paths) {
      ctx.beginPath();
      for (const [i, pointIndex] of path.entries()) {
        const p = points[pointIndex];
        if (i === 0) ctx.moveTo(x(p.x), y(p.y));
        else ctx.lineTo(x(p.x), y(p.y));
      }
      ctx.stroke();
    }
    for (const [i, p] of points.entries()) {
      ctx.beginPath();
      ctx.arc(x(p.x), y(p.y), i === 8 ? 5.5 : 2.7, 0, Math.PI * 2);
      ctx.fillStyle = i === 8 ? "#ffba69" : "#dafae8";
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = "#163c30";
      ctx.stroke();
    }
    const pointer = hand.pointer;
    if (!pointer) continue;
    const start = pointer.tip;
    const endX = x(start.x + pointer.direction.x * 0.16);
    const endY = y(start.y + pointer.direction.y * 0.16);
    const angle = Math.atan2(endY - y(start.y), endX - x(start.x));
    ctx.strokeStyle = "#ffba69";
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(x(start.x), y(start.y));
    ctx.lineTo(endX, endY);
    ctx.lineTo(endX - 9 * Math.cos(angle - 0.48), endY - 9 * Math.sin(angle - 0.48));
    ctx.moveTo(endX, endY);
    ctx.lineTo(endX - 9 * Math.cos(angle + 0.48), endY - 9 * Math.sin(angle + 0.48));
    ctx.stroke();
  }
  ctx.restore();
}
