import React, { useState } from 'react';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { AssetDetail } from '../types';
import { Modal } from './Modal';

export type AssetCoverState = Pick<AssetDetail, 'previews' | 'cover_preview_id' | 'primary_preview_url'>;

const originLabels: Record<string, string> = {
  uploaded_cover: 'Uploaded artwork',
  zip_artwork: 'ZIP artwork',
  uasset_render: 'Unreal editor thumbnail',
  wikipedia: 'Reference image',
  local: 'Local preview',
};

export function AssetCoverModal({ asset, open, onClose, onChange }: {
  asset: AssetDetail;
  open: boolean;
  onClose: () => void;
  onChange: (state: AssetCoverState) => void;
}) {
  const { notify } = useAuth();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const endpoint = `/api/assets/${encodeURIComponent(asset.id)}/cover`;
  const images = asset.previews.filter((preview) => preview.media_type === 'image');
  const standaloneZip = asset.package_format === 'zip' && asset.relative_path?.toLowerCase().endsWith('.zip');

  const changeCover = async (suffix: string, options: RequestInit, message: string) => {
    setBusy(true);
    try {
      const state = await api<AssetCoverState>(endpoint + suffix, options);
      onChange(state);
      notify(message, 'success');
      if (options.body instanceof FormData) setFile(null);
      return true;
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not update the cover image', 'error');
      return false;
    } finally {
      setBusy(false);
    }
  };

  const select = (previewId: string | null) => changeCover('', {
    method: 'PUT', body: JSON.stringify({ preview_id: previewId }),
  }, previewId ? 'Cover image updated' : 'Automatic cover restored');

  return (
    <Modal open={open} onClose={() => { if (!busy) { setFile(null); onClose(); } }} title="Cover Image" maxWidth={740}>
      <form
        style={{ display: 'flex', alignItems: 'flex-end', gap: 10, flexWrap: 'wrap', marginBottom: 14 }}
        onSubmit={(event) => {
          event.preventDefault();
          if (!file) return;
          const form = event.currentTarget;
          const body = new FormData();
          body.append('file', file);
          void changeCover('', { method: 'POST', body }, 'Artwork uploaded and set as the cover')
            .then((saved) => { if (saved) form.reset(); });
        }}
      >
        <div className="field" style={{ flex: '1 1 220px', minWidth: 0, margin: 0 }}>
          <label htmlFor="cover-upload">Upload artwork</label>
          <input id="cover-upload" className="input" type="file" accept="image/jpeg,image/png,image/webp" disabled={busy}
            onChange={(event) => setFile(event.target.files?.[0] ?? null)} />
        </div>
        <button className="btn btn-primary" type="submit" disabled={!file || busy}>Upload and Set Cover</button>
      </form>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14 }}>
        {standaloneZip && (
          <button type="button" className="btn btn-sm" disabled={busy}
            onClick={() => changeCover('/discover', { method: 'POST' }, 'ZIP artwork is available below')}>
            Find ZIP Artwork
          </button>
        )}
        {asset.cover_preview_id && (
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => select(null)}>
            Restore Automatic Cover
          </button>
        )}
      </div>
      {images.length === 0 ? <p className="empty-state">No cover images are available yet.</p> : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 180px), 1fr))', gap: 10 }}>
          {images.map((preview) => (
            <div key={preview.id} style={{ minWidth: 0, padding: 8, background: 'var(--bg-input)', borderRadius: 'var(--radius-md)' }}>
              <img src={preview.url} alt="" loading="lazy"
                style={{ width: '100%', aspectRatio: '16 / 10', objectFit: 'contain', display: 'block' }} />
              <p style={{ margin: '6px 0', fontSize: 12, color: 'var(--text-secondary)' }}>
                {originLabels[preview.origin] || 'Catalog preview'}
                {preview.width && preview.height ? ` · ${preview.width} × ${preview.height}` : ''}
                {asset.primary_preview_url === preview.url ? ' · Current cover' : ''}
              </p>
              <button type="button" className="btn btn-sm" disabled={busy || asset.cover_preview_id === preview.id}
                aria-label={`Use ${originLabels[preview.origin] || 'catalog preview'} as cover`} onClick={() => select(preview.id)}>
                Use as Cover
              </button>
            </div>
          ))}
        </div>
      )}
    </Modal>
  );
}
