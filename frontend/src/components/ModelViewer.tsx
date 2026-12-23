import React, { useEffect, useRef, useState } from 'react';
import { RotateCcw, ZoomIn, ZoomOut } from 'lucide-react';

interface MeshData {
  vertices: [number, number, number][];
  indices: number[];
  mesh_count?: number;
  material_count?: number;
}

interface Props {
  url: string;
  title: string;
}

export const ModelViewer: React.FC<Props> = ({ url, title }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [mesh, setMesh] = useState<MeshData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [yaw, setYaw] = useState(0.65);
  const [pitch, setPitch] = useState(0.42);
  const [zoom, setZoom] = useState(1.0);
  const dragRef = useRef<{ x: number; y: number; yaw: number; pitch: number } | null>(null);

  useEffect(() => {
    let active = true;
    setMesh(null);
    setError(null);
    fetch(url, { credentials: 'include' })
      .then((res) => {
        if (!res.ok) throw new Error(`Preview unavailable (${res.status})`);
        return res.json();
      })
      .then((data: MeshData) => {
        if (active) setMesh(data);
      })
      .catch((err: Error) => {
        if (active) setError(err.message || 'Unable to load 3D mesh');
      });
    return () => {
      active = false;
    };
  }, [url]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !mesh) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const width = canvas.width;
    const height = canvas.height;
    ctx.fillStyle = '#0e121a';
    ctx.fillRect(0, 0, width, height);

    const cy = Math.cos(yaw);
    const sy = Math.sin(yaw);
    const cp = Math.cos(pitch);
    const sp = Math.sin(pitch);
    const scale = Math.min(width, height) * 0.36 * zoom;

    const rotated: [number, number, number][] = [];
    const projected: [number, number, number][] = [];
    for (const [x, y, z] of mesh.vertices) {
      const rx = x * cy - z * sy;
      const rz = x * sy + z * cy;
      const ry = y * cp - rz * sp;
      const rz2 = y * sp + rz * cp;
      rotated.push([rx, ry, rz2]);
      const persp = 3.0 / Math.max(1.0, 3.0 - rz2);
      projected.push([width * 0.5 + rx * scale * persp, height * 0.5 - ry * scale * persp, rz2]);
    }

    const tris: [number, number, number, number][] = [];
    for (let i = 0; i + 2 < mesh.indices.length; i += 3) {
      const a = mesh.indices[i];
      const b = mesh.indices[i + 1];
      const c = mesh.indices[i + 2];
      if (!projected[a] || !projected[b] || !projected[c]) continue;
      const depth = (projected[a][2] + projected[b][2] + projected[c][2]) / 3;
      tris.push([depth, a, b, c]);
    }
    tris.sort((t1, t2) => t1[0] - t2[0]);

    const lx = 0.45;
    const ly = 0.72;
    const lz = 0.53;
    ctx.lineWidth = 0.8;
    for (const [, a, b, c] of tris) {
      const va = rotated[a];
      const vb = rotated[b];
      const vc = rotated[c];
      const ux = vb[0] - va[0];
      const uy = vb[1] - va[1];
      const uz = vb[2] - va[2];
      const vx = vc[0] - va[0];
      const vy = vc[1] - va[1];
      const vz = vc[2] - va[2];
      const nx = uy * vz - uz * vy;
      const ny = uz * vx - ux * vz;
      const nz = ux * vy - uy * vx;
      const len = Math.hypot(nx, ny, nz) || 1;
      const ndotl = Math.max(0.15, Math.abs((nx * lx + ny * ly + nz * lz) / len));
      ctx.fillStyle = `rgb(${Math.round(42 + 120 * ndotl)}, ${Math.round(92 + 115 * ndotl)}, ${Math.round(128 + 110 * ndotl)})`;
      ctx.strokeStyle = 'rgba(200, 232, 250, 0.55)';
      ctx.beginPath();
      ctx.moveTo(projected[a][0], projected[a][1]);
      ctx.lineTo(projected[b][0], projected[b][1]);
      ctx.lineTo(projected[c][0], projected[c][1]);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }
  }, [mesh, yaw, pitch, zoom]);

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    dragRef.current = { x: e.clientX, y: e.clientY, yaw, pitch };
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!dragRef.current) return;
    const dx = e.clientX - dragRef.current.x;
    const dy = e.clientY - dragRef.current.y;
    setYaw(dragRef.current.yaw + dx * 0.01);
    setPitch(Math.max(-1.45, Math.min(1.45, dragRef.current.pitch + dy * 0.01)));
  };

  const onPointerUp = () => {
    dragRef.current = null;
  };

  if (error) {
    return (
      <div style={{ padding: 24, textAlign: 'center', color: 'var(--text-muted)' }}>
        {error}
      </div>
    );
  }

  return (
    <div style={{ width: '100%', display: 'flex', flexDirection: 'column', background: '#0e121a' }}>
      <canvas
        ref={canvasRef}
        width={768}
        height={480}
        aria-label={`Interactive 3D preview for ${title}`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        style={{ width: '100%', height: 'auto', maxHeight: 480, display: 'block', cursor: 'grab', touchAction: 'none' }}
      />
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          padding: '8px 12px',
          borderTop: '1px solid var(--border-subtle)',
          fontSize: 12,
          color: 'var(--text-muted)',
          flexWrap: 'wrap',
        }}
      >
        <span className="mono">
          {mesh
            ? `${mesh.mesh_count ?? 1} mesh · ${mesh.vertices.length.toLocaleString()} verts · ${Math.floor(mesh.indices.length / 3).toLocaleString()} tris`
            : 'Loading 3D geometry…'}
        </span>
        <div style={{ display: 'flex', gap: 4 }}>
          <button
            type="button"
            className="btn btn-sm btn-ghost btn-icon"
            aria-label="Zoom in"
            onClick={() => setZoom((z) => Math.min(2.6, Number((z + 0.2).toFixed(2))))}
          >
            <ZoomIn size={14} />
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost btn-icon"
            aria-label="Zoom out"
            onClick={() => setZoom((z) => Math.max(0.4, Number((z - 0.2).toFixed(2))))}
          >
            <ZoomOut size={14} />
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost btn-icon"
            aria-label="Reset view"
            onClick={() => {
              setYaw(0.65);
              setPitch(0.42);
              setZoom(1.0);
            }}
          >
            <RotateCcw size={14} />
          </button>
        </div>
      </div>
    </div>
  );
};
