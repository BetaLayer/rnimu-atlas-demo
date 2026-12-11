// Coordinates are registered in the same absolute, Y-up metre frame as the atlas.
export function readLayer(snapshot, level) {
  if (snapshot?.status !== 'ready' || snapshot.schema !== 1 || snapshot.frame !== 'campus_xyz_y_up_m' ||
      snapshot.level !== level || !/^[a-f0-9]{64}$/.test(snapshot.version) ||
      !Number.isFinite(snapshot.voxel_m) || snapshot.voxel_m <= 0 ||
      !Array.isArray(snapshot.voxels) || !snapshot.voxels.length) return null;
  const valid = row => Array.isArray(row) && row.length === 6 &&
    row.every((v,i) => i < 3 ? Number.isFinite(v) : Number.isInteger(v) && v >= 0 && v <= 255);
  return snapshot.voxels.every(valid) ? snapshot : null;
}

export function markLayer(host, layer) {
  if (layer) {
    host.dataset.modelVersion = layer.version;
    host.dataset.modelVoxels = String(layer.voxels.length);
  } else {
    delete host.dataset.modelVersion;
    delete host.dataset.modelVoxels;
  }
}
