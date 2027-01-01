import React, { useEffect, useRef, useState } from 'react';
import { Loader2, Search } from 'lucide-react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { assetPagePath } from '../assetLinks';
import { AssetSummary } from '../types';
import { AssetCard } from './AssetCard';
import { Modal } from './Modal';

interface ImageSearchResponse {
  items: { id: string; title: string; asset?: AssetSummary }[];
  unavailable_reason: string | null;
}

interface Props {
  libraries: { id: string; name: string }[];
  initialLibraryId: string;
  librarySetId?: string;
  isAdmin: boolean;
  onClose: () => void;
}

const MAX_IMAGE_BYTES = 12 * 1024 * 1024;

function unavailableMessage(reason: string): string {
  switch (reason) {
    case 'inference_disabled_for_library':
    case 'inference_disabled_for_scope':
      return 'Image search needs AI processing enabled for a library you can search.';
    case 'image_embedding_provider_unavailable':
      return 'No image embedding server is available. Check that an AI server has a working Image Embedding Model.';
    case 'invalid_query_image':
      return 'Depot could not read this image. Try a JPEG, PNG, or WebP file.';
    default:
      return `The image embedding server could not complete the search. ${reason}`;
  }
}

export function ImageSearchDialog({ libraries, initialLibraryId, librarySetId, isAdmin, onClose }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string>();
  const [libraryId, setLibraryId] = useState(initialLibraryId);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ImageSearchResponse | null>(null);
  const [error, setError] = useState('');
  const requestRef = useRef<AbortController | null>(null);

  useEffect(() => () => requestRef.current?.abort(), []);

  useEffect(() => {
    if (!file) {
      setPreview(undefined);
      return;
    }
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  const search = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!file || requestRef.current) return;
    const body = new FormData();
    body.set('file', file);
    body.set('include_assets', 'true');
    if (librarySetId) body.set('library_set_id', librarySetId);
    if (libraryId) body.set('library_id', libraryId);

    const controller = new AbortController();
    requestRef.current = controller;
    setBusy(true);
    setError('');
    setResult(null);
    try {
      const response = await api<ImageSearchResponse>('/api/search/image', {
        method: 'POST', body, signal: controller.signal,
      });
      if (!controller.signal.aborted) setResult(response);
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : 'Could not search by image.');
      }
    } finally {
      requestRef.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  };

  return (
    <Modal open onClose={onClose} title="Search by Image" wide>
      <form onSubmit={search} style={{ display: 'grid', gap: 12 }}>
        <p style={{ margin: 0, color: 'var(--text-secondary)' }}>
          Find assets with similar previews. Depot sends a resized copy of your reference image to the configured AI server.
        </p>
        <div style={{ display: 'flex', alignItems: 'flex-end', gap: 10, flexWrap: 'wrap' }}>
          <div className="field" style={{ flex: '1 1 240px', minWidth: 0, margin: 0 }}>
            <label htmlFor="image-search-file">Reference image</label>
            <input
              id="image-search-file"
              type="file"
              className="input"
              accept="image/jpeg,image/png,image/webp"
              disabled={busy}
              autoFocus
              onChange={(event) => {
                const picked = event.target.files?.[0] ?? null;
                const tooLarge = picked !== null && picked.size > MAX_IMAGE_BYTES;
                setFile(tooLarge ? null : picked);
                setResult(null);
                setError(tooLarge ? 'Choose an image up to 12 MB.' : '');
                if (tooLarge) event.target.value = '';
              }}
              aria-describedby="image-search-file-help"
            />
          </div>
          <div className="field" style={{ flex: '1 1 170px', margin: 0 }}>
            <label htmlFor="image-search-library">Search in</label>
            <select id="image-search-library" className="select" value={libraryId} disabled={busy} onChange={(event) => {
              setLibraryId(event.target.value);
              setResult(null);
            }}>
              <option value="">All libraries</option>
              {initialLibraryId && !libraries.some((library) => library.id === initialLibraryId) && (
                <option value={initialLibraryId}>Current library</option>
              )}
              {libraries.map((library) => <option key={library.id} value={library.id}>{library.name}</option>)}
            </select>
          </div>
          <button type="submit" className="btn btn-primary" disabled={!file || busy}>
            {busy ? <Loader2 size={15} className="spin" /> : <Search size={15} />}
            {busy ? 'Searching…' : 'Find Similar Assets'}
          </button>
        </div>
        <small id="image-search-file-help" style={{ color: 'var(--text-secondary)' }}>JPEG, PNG, or WebP up to 12 MB</small>
        {preview && <img src={preview} alt="Selected reference" style={{ display: 'block', maxWidth: '100%', maxHeight: 160, borderRadius: 'var(--radius-sm)' }} />}
      </form>

      {busy && <p role="status" style={{ color: 'var(--text-secondary)' }}>Comparing your image with indexed previews…</p>}
      {error && <p role="alert" style={{ color: 'var(--text-secondary)' }}>{error}</p>}
      {result && (
        <section aria-label="Image search results" style={{ marginTop: 16 }}>
          {result.unavailable_reason || result.items.length === 0 ? (
            <div role="status" className="panel">
              {result.unavailable_reason
                ? unavailableMessage(result.unavailable_reason)
                : 'No compatible indexed previews were found. Enable AI processing for the library and let Depot analyze its previews.'}
              {isAdmin && result.unavailable_reason !== 'invalid_query_image' && (
                <div style={{ marginTop: 8 }}><Link to="/admin?tab=ai" onClick={onClose}>Open AI &amp; Models</Link></div>
              )}
            </div>
          ) : (
            <>
              <h3 role="status" style={{ margin: '0 0 12px', fontSize: 14 }}>
                {result.items.length} {result.items.length === 1 ? 'match' : 'matches'} by visual similarity
              </h3>
              <div className="asset-grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 195px), 1fr))' }}>
                {result.items.map((item) => item.asset
                  ? <AssetCard key={item.id} asset={item.asset} showSelect={false} />
                  : <Link key={item.id} className="panel" to={assetPagePath(item)}>{item.title}</Link>)}
              </div>
            </>
          )}
        </section>
      )}
    </Modal>
  );
}
