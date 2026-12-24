// SVG path (400x400 viewBox) of the logo spiral, shared by the splash screen
// and the alternative hero.
export function buildSpiralPath({
  turns = 3,
  tail = 0.15,
  cx = 200,
  cy = 200,
  maxR = 176,
  steps = 280,
} = {}) {
  const bodyTheta = turns * Math.PI * 2
  const maxTheta = (turns + tail) * Math.PI * 2
  const points = []
  for (let i = 0; i <= steps; i += 1) {
    const theta = (i / steps) * maxTheta
    const r = 8 + (theta / bodyTheta) * (maxR - 8)
    // Start pointing right-down (like the inner end of the logo) and wind
    // clockwise outward, so the loose tail also ends right-down.
    const angle = theta + Math.PI * 0.35
    points.push([cx + Math.cos(angle) * r * 1.06, cy + Math.sin(angle) * r])
  }
  return points
    .map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(1)} ${y.toFixed(1)}`)
    .join(' ')
}
