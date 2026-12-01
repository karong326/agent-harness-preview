export function clampSplit(ratio, width) {
  if (!Number.isFinite(ratio) || !Number.isFinite(width) || width <= 0) return 0.5;
  const minimum = Math.min(220, width / 2) / width;
  return Math.min(1 - minimum, Math.max(minimum, ratio));
}

export function splitAtPointer(clientX, left, width) {
  return clampSplit((clientX - left) / width, width);
}
