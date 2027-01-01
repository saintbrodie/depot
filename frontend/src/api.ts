export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string> | undefined),
  };
  if (options.body && typeof options.body === 'string' && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch(path, {
    ...options,
    headers,
    credentials: 'include',
  });
  if (!resp.ok) {
    let msg = `Request failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (typeof data.detail === 'string') msg = data.detail;
      else if (typeof data.detail?.message === 'string') msg = data.detail.message;
      else if (data.message) msg = data.message;
    } catch {
      // ignore non-JSON error
    }
    throw new ApiError(resp.status, msg);
  }
  if (resp.status === 204) return undefined as T;
  return resp.json();
}

export function formatBytes(bytes: number, allowZero = false): string {
  if (!bytes || bytes <= 0) return allowZero ? '0 B' : '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

export function formatMarketplaceLabel(m: string): string {
  const map: Record<string, string> = {
    fab: 'Fab',
    ue_marketplace: 'UE Marketplace',
    polyhaven: 'Poly Haven',
    sketchfab: 'Sketchfab',
    unity_asset_store: 'Unity Asset Store',
    turbosquid: 'TurboSquid',
    envato: 'Envato',
    synty: 'Synty Store',
    worldbld: 'WorldBLD',
    gumroad: 'Gumroad',
    artstation: 'ArtStation',
    itch: 'itch.io',
    github: 'GitHub',
    youtube: 'YouTube',
    wikipedia: 'Wikipedia',
    other: 'External Link',
  };
  return map[m] || m.replace(/_/g, ' ');
}

export function isReferenceMarketplace(m: string): boolean {
  return ['wikipedia', 'youtube', 'github', 'other'].includes((m || '').toLowerCase());
}

export function formatJobType(jobType: string): string {
  const map: Record<string, string> = {
    scan_library: 'Library Scan',
    enrich_library: 'Library Enrichment',
    enrich_asset: 'Asset Enrichment',
    reindex_asset: 'Asset Reindex',
    cache_cleanup: 'Archive Cache Cleanup',
  };
  return map[jobType] || jobType.replace(/_/g, ' ');
}

export function cleanDisplayText(text: string): string {
  return text.replace(/[\uf000-\uf8ff]+/g, ' | ');
}

export function formatFormatLabel(fmt: string): string {
  const map: Record<string, string> = {
    uproject: 'UE Project',
    uplugin: 'UE Plugin',
    vaultcache: 'Vault Cache',
    extracted_folder: 'Folder',
    unity: 'Unity',
    unitypackage: 'Unity Pack',
    godot: 'Godot',
    pbr_material: 'PBR Material',
    webfont: 'Webfont Kit',
    blend: 'Blender',
    c4d: 'Cinema 4D',
    hip: 'Houdini',
    image_sequence: 'Image Seq',
    aep: 'After Effects',
    aet: 'AE Template',
    aepx: 'After Effects',
    prproj: 'Premiere',
    drp: 'DaVinci',
    key: 'Keynote',
    pages: 'Pages',
    numbers: 'Numbers',
    fcpbundle: 'Final Cut',
    logicx: 'Logic Pro',
    garageband: 'GarageBand',
    zip: 'ZIP',
    rar: 'RAR',
    '7z': '7Z',
    multipart_7z: '7Z Split',
    multipart_zip: 'ZIP Split',
    multipart_rar: 'RAR Split',
    mixed: 'Multi-Format',
  };
  return map[fmt] || fmt.toUpperCase();
}

export const STREAMABLE_AUDIO_FORMATS = new Set(['mp3', 'wav', 'ogg', 'm4a', 'flac', 'aif', 'aiff']);
export const STREAMABLE_VIDEO_FORMATS = new Set(['mp4', 'webm', 'mov']);

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return 'Never';
  const d = new Date(iso);
  const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
  if (diffSec < 60) return 'Just now';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

export async function planItemDelivery(
  itemId: string,
  params: {
    scope?: string;
    version_id?: string | null;
    selected_member_ids?: string[];
  } = {},
) {
  return api<import('./types').DeliveryPlan>(`/api/items/${encodeURIComponent(itemId)}/delivery-plan`, {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export async function executeItemDeliveryDownload(
  itemId: string,
  params: {
    scope?: string;
    version_id?: string | null;
    selected_member_ids?: string[];
    selection_revision?: string;
  },
  fallbackFilename: string,
): Promise<void> {
  const resp = await fetch(`/api/items/${encodeURIComponent(itemId)}/deliver`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  if (!resp.ok) {
    let msg = `Delivery failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (typeof data.detail === 'string') msg = data.detail;
    } catch {
      // ignore
    }
    throw new ApiError(resp.status, msg);
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fallbackFilename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
