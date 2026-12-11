const radians = Math.PI / 180;
const meanEarthRadius = 6_371_000;

function validPoint(point) {
  return point && Number.isFinite(point.lng) && Math.abs(point.lng) <= 180
    && Number.isFinite(point.lat) && Math.abs(point.lat) <= 90;
}

// Origin and POIs must be in the same coordinate system (GCJ-02 in this app).
// x is the horizontal projection onto a level, unmirrored camera image. y is
// a label lane. The POI data supplies neither altitude nor a facade outline.
export function projectPlaces(origin, places, headingDegrees, { horizontalFov = 65, rows = 3 } = {}) {
  if (!validPoint(origin) || !Number.isFinite(headingDegrees) || !Array.isArray(places)
    || !(horizontalFov > 0 && horizontalFov < 180) || !Number.isInteger(rows) || rows < 1) return [];

  const lat1 = origin.lat * radians;
  const halfView = horizontalFov * radians / 2;
  const visible = [];
  for (const place of places) {
    if (!validPoint(place?.location)) continue;
    const lat2 = place.location.lat * radians;
    const deltaLng = (place.location.lng - origin.lng) * radians;
    const east = Math.cos(lat2) * Math.sin(deltaLng);
    const north = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(deltaLng);
    const arc = Math.atan2(Math.hypot(east, north),
      Math.sin(lat1) * Math.sin(lat2) + Math.cos(lat1) * Math.cos(lat2) * Math.cos(deltaLng));
    const distanceMeters = meanEarthRadius * arc;
    if (distanceMeters < 1) continue;
    const bearing = (Math.atan2(east, north) / radians + 360) % 360;
    const relative = (bearing - headingDegrees) * radians;
    const angle = Math.atan2(Math.sin(relative), Math.cos(relative));
    if (Math.abs(angle) > halfView) continue;
    const x = 0.5 + 0.5 * Math.tan(angle) / Math.tan(halfView);
    visible.push({ place, x, bearing, distanceMeters });
  }

  // Nearest POIs get first choice of lane when several share a bearing.
  visible.sort((a, b) => a.distanceMeters - b.distanceMeters);
  const lanes = Array.from({ length: rows }, (_, index) => ({
    y: rows === 1 ? 0.5 : 0.24 + 0.52 * index / (rows - 1), centers: [],
  })).sort((a, b) => Math.abs(a.y - 0.5) - Math.abs(b.y - 0.5));
  const labels = [];
  for (const item of visible) {
    const labelCenter = Math.max(0.12, Math.min(0.88, item.x));
    const lane = lanes.find(row => row.centers.every(x => Math.abs(x - labelCenter) >= 0.25));
    if (!lane) continue;
    lane.centers.push(labelCenter);
    labels.push({ ...item, y: lane.y });
  }
  return labels;
}
