import { useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { AssetDetail, ProductMember } from '../types';

const size = 160;
const origins = new Set(['photography', 'derivative_texture', 'local']);
const roles = ['albedo', 'normal', 'roughness', 'metallic'];

async function mapPixels(member: ProductMember, signal: AbortSignal): Promise<ImageData | undefined> {
  if (!member.asset_id) return;
  const asset = await api<AssetDetail>(`/api/assets/${member.asset_id}`, { signal });
  const map = asset.previews.find(preview => preview.media_type === 'image' && origins.has(preview.origin));
  if (!map || !map.url?.startsWith('/api/media/thumbnails/')) return;
  const response = await fetch(map.url, { credentials: 'include', signal });
  if (!response.ok) return;
  const bitmap = await createImageBitmap(await response.blob());
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = size;
  const context = canvas.getContext('2d');
  context?.drawImage(bitmap, 0, 0, size, size);
  bitmap.close();
  return context?.getImageData(0, 0, size, size);
}

export function MaterialSphere({ members }: { members: ProductMember[] }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [rotation, setRotation] = useState(0);
  const [maps, setMaps] = useState<Record<string, ImageData>>({});

  useEffect(() => {
    const controller = new AbortController();
    setMaps({});
    void Promise.allSettled(roles.map(async role => {
      const member = members.find(candidate => candidate.role === role);
      return member ? [role, await mapPixels(member, controller.signal)] as const : undefined;
    })).then(results => {
      if (controller.signal.aborted) return;
      const next: Record<string, ImageData> = {};
      for (const result of results) {
        if (result.status === 'fulfilled' && result.value?.[1]) next[result.value[0]] = result.value[1];
      }
      setMaps(next);
    });
    return () => controller.abort();
  }, [members]);

  useEffect(() => {
    const context = canvas.current?.getContext('2d');
    if (!context) return;
    const frame = context.createImageData(size, size);
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) {
        const nx = (x + 0.5 - size / 2) / (size / 2);
        const ny = (y + 0.5 - size / 2) / (size / 2);
        const radius = nx * nx + ny * ny;
        if (radius >= 1) continue;
        const nz = Math.sqrt(1 - radius);
        const u = (0.5 + Math.atan2(nx, nz) / (2 * Math.PI) + rotation / 360) % 1;
        const v = 0.5 + Math.asin(ny) / Math.PI;
        const sample = 4 * (Math.min(size - 1, Math.floor(v * size)) * size + Math.floor(u * size));
        const roughness = (maps.roughness?.data[sample] ?? 150) / 255;
        const metal = (maps.metallic?.data[sample] ?? 0) / 255;
        const perturb = ((maps.normal?.data[sample] ?? 128) - 128) / 700;
        const lambert = Math.max(0, nz * 0.82 - nx * 0.35 - ny * 0.45 + perturb);
        const specular = Math.max(0, nz * 0.93 - nx * 0.2 - ny * 0.26) ** (6 + (1 - roughness) * 38);
        const out = 4 * (y * size + x);
        for (let channel = 0; channel < 3; channel++) {
          const albedo = maps.albedo?.data[sample + channel] ?? 156;
          frame.data[out + channel] = albedo * (0.18 + 0.7 * lambert) + (35 + metal * 70) * specular;
        }
        frame.data[out + 3] = 255;
      }
    }
    context.putImageData(frame, 0, 0);
  }, [maps, rotation]);

  return <div>
    <canvas ref={canvas} width={size} height={size} role="img" aria-label="Material on a lit sphere"
      style={{ width: 240, maxWidth: '100%' }} />
    <div><label>Rotate material
      <input type="range" min={0} max={360} value={rotation} onChange={event => setRotation(Number(event.target.value))} />
    </label></div>
    {Object.keys(maps).length === 0 && <p role="status">Preview uses a neutral surface while map previews are unavailable.</p>}
  </div>;
}
