import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  ChevronDown,
  Copy,
  Download,
  Edit3,
  ExternalLink,
  FileArchive,
  FolderPlus,
  Heart,
  RefreshCw,
  Settings2,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  api,
  cleanDisplayText,
  executeItemDeliveryDownload,
  formatBytes,
  formatDate,
  formatFormatLabel,
  formatMarketplaceLabel,
  isReferenceMarketplace,
  planItemDelivery,
  STREAMABLE_AUDIO_FORMATS,
  STREAMABLE_VIDEO_FORMATS,
} from '../api';
import { useAuth } from '../AuthContext';
import { ConfirmDialog, Modal } from '../components/Modal';
import { ModelViewer } from '../components/ModelViewer';
import { PhotoGroupPanel } from '../components/PhotoGroupPanel';
import ZipExportPanel from '../components/ZipExportPanel';
import { AssetDetail, CollectionSummary, DeliveryPlan, ProductDetail } from '../types';

type GalleryBackdrop = 'dark' | 'mid' | 'checker';

export const AssetDetailPage: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const [searchParams] = useSearchParams();
  const zipMember = searchParams.get('zip') || '';
  const { user, isGuest, notify } = useAuth();
  const [asset, setAsset] = useState<AssetDetail | null>(null);
  const [productDetail, setProductDetail] = useState<ProductDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const assetLoadRevision = useRef(0);
  const [activeMediaIdx, setActiveMediaIdx] = useState(0);
  const [backdrop, setBackdrop] = useState<GalleryBackdrop>('dark');
  const [vectorZoom, setVectorZoom] = useState<1 | 2>(1);
  const [tab, setTab] = useState<'overview' | 'contents' | 'sources' | 'manifest' | 'components' | 'notes'>('overview');
  const [memberSearch, setMemberSearch] = useState('');
  const [memberRoleFilter, setMemberRoleFilter] = useState('');
  const [deliveryPlan, setDeliveryPlan] = useState<DeliveryPlan | null>(null);
  const [deliveryBusy, setDeliveryBusy] = useState(false);
  const lastDecisionId = productDetail?.grouping?.decision_id;

  const [manifest, setManifest] = useState<any | null>(null);
  const [manifestLoading, setManifestLoading] = useState(false);
  const [manifestFilter, setManifestFilter] = useState('');

  const [tagInput, setTagInput] = useState('');
  const [noteInput, setNoteInput] = useState('');
  const [noteVis, setNoteVis] = useState<'team' | 'private' | 'admin'>('team');
  const [noteToDelete, setNoteToDelete] = useState<string | null>(null);
  const [collections, setCollections] = useState<CollectionSummary[]>([]);
  const [selectedCol, setSelectedCol] = useState('');

  const [manageOpen, setManageOpen] = useState(false);
  const manageRef = useRef<HTMLDivElement>(null);

  const [editOpen, setEditOpen] = useState(false);
  const [editTitle, setEditTitle] = useState('');
  const [editDesc, setEditDesc] = useState('');
  const [editPublisher, setEditPublisher] = useState('');
  const [editCat, setEditCat] = useState('');
  const [resetMetadataFields, setResetMetadataFields] = useState<string[]>([]);
  const [categories, setCategories] = useState<{ slug: string; name: string }[]>([]);

  const loadAsset = useCallback(async () => {
    if (!id) return;
    const revision = ++assetLoadRevision.current;
    setLoading(true);
    try {
      const [assetRes, itemRes] = await Promise.allSettled([
        api<AssetDetail>(`/api/assets/${id}`),
        api<ProductDetail>(`/api/items/${id}`),
      ]);
      if (revision !== assetLoadRevision.current) return;
      const loadedProduct = itemRes.status === 'fulfilled' ? itemRes.value : null;
      setProductDetail(loadedProduct);
      if (assetRes.status === 'fulfilled') {
        const data = assetRes.value;
        setAsset(data);
        setActiveMediaIdx(0);
        setVectorZoom(1);
        setBackdrop((data.package_format || '').toLowerCase() === 'svg' ? 'checker' : 'dark');
      } else if (loadedProduct) {
        // Virtual item/product or sequence without a physical Asset row
        setAsset(null);
      } else {
        setAsset(null);
        notify('Asset not found', 'error');
      }
    } finally {
      if (revision === assetLoadRevision.current) setLoading(false);
    }
  }, [id, notify]);

  // Reset stale manifest / filter / tab whenever switching to another asset
  useEffect(() => {
    setManifest(null);
    setManifestFilter('');
    setTab(zipMember ? 'components' : 'overview');
    setManageOpen(false);
  }, [id, zipMember]);

  useEffect(() => {
    loadAsset();
    api<{ items: CollectionSummary[] }>('/api/collections').then((r) => setCollections(r.items)).catch(() => {});
    api<{ items: { slug: string; name: string }[] }>('/api/categories').then((r) => setCategories(r.items)).catch(() => {});
  }, [loadAsset]);

  // Keyboard gallery navigation
  useEffect(() => {
    const count = asset?.previews?.length || 0;
    if (count <= 1) return;
    const onKey = (e: KeyboardEvent) => {
      const tag = document.activeElement?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (e.key === 'ArrowRight') {
        setActiveMediaIdx((i) => (i + 1) % count);
      } else if (e.key === 'ArrowLeft') {
        setActiveMediaIdx((i) => (i - 1 + count) % count);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [asset?.previews?.length]);

  useEffect(() => {
    if (!manageOpen) return;
    const onClickOutside = (e: MouseEvent) => {
      if (manageRef.current && !manageRef.current.contains(e.target as Node)) {
        setManageOpen(false);
      }
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setManageOpen(false);
    };
    document.addEventListener('mousedown', onClickOutside);
    window.addEventListener('keydown', onEsc);
    return () => {
      document.removeEventListener('mousedown', onClickOutside);
      window.removeEventListener('keydown', onEsc);
    };
  }, [manageOpen]);

  const loadManifest = async (refresh = false) => {
    if (!id) return;
    setManifestLoading(true);
    try {
      const data = await api(`/api/assets/${id}/manifest?refresh=${refresh ? 'true' : 'false'}`);
      setManifest(data);
    } catch (err: any) {
      notify(err.message || 'Could not read package manifest', 'error');
    } finally {
      setManifestLoading(false);
    }
  };

  useEffect(() => {
    if (tab === 'manifest' && !manifest && !manifestLoading) {
      loadManifest(false);
    }
  }, [tab, id]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleGroupDecision = async (action: 'keep_together' | 'show_separately' | 'ignore') => {
    if (!productDetail) return;
    try {
      await api<{ decision_id: string }>(`/api/items/${productDetail.item_id}/decisions`, {
        method: 'POST',
        body: JSON.stringify({ action, reason: `User selected ${action}` }),
      });
      notify(`Updated grouping decision: ${action.replace(/_/g, ' ')}`, 'success');
      loadAsset();
    } catch (err: any) {
      notify(err.message || 'Could not update grouping decision', 'error');
    }
  };

  const handleUndoGroupDecision = async () => {
    if (!productDetail || !lastDecisionId) return;
    try {
      await api(`/api/items/${productDetail.item_id}/decisions/${lastDecisionId}/undo`, { method: 'POST' });
      notify('Reverted grouping decision', 'info');
      loadAsset();
    } catch (err: any) {
      notify(err.message || 'Could not undo decision', 'error');
    }
  };

  const addToCol = async () => {
    const targetId = asset?.id ?? productDetail?.item_id;
    if (!selectedCol || !targetId) return;
    try {
      await api(`/api/collections/${selectedCol}/assets`, {
        method: 'POST',
        body: JSON.stringify({ asset_id: targetId }),
      });
      notify('Added to collection', 'success');
      setSelectedCol('');
      loadAsset();
    } catch (err: any) {
      notify(err.message || 'Failed to add to collection', 'error');
    }
  };

  const handlePlanAndDeliver = async (scope: string, versionId?: string | null) => {
    const targetId = productDetail?.item_id || asset?.id;
    if (!targetId) return;
    setDeliveryBusy(true);
    try {
      const plan = await planItemDelivery(targetId, { scope, version_id: versionId ?? undefined });
      setDeliveryPlan(plan);
      if (!plan.eligible) {
        notify(plan.blocker_reason || 'Delivery is blocked', 'error');
        return;
      }
      await executeItemDeliveryDownload(
        targetId,
        { scope: plan.scope, version_id: plan.version_id, selection_revision: plan.selection_revision },
        plan.output_filename,
      );
      notify(`Downloaded ${plan.output_filename} (${plan.member_count} files)`, 'success');
    } catch (err: any) {
      notify(err.message || 'Delivery failed', 'error');
    } finally {
      setDeliveryBusy(false);
    }
  };

  if (loading || (asset && asset.id !== id && !productDetail)) return <div className="page-container empty-state">Loading asset…</div>;
  if (!asset && productDetail) {
    // Virtual product / image sequence view backed by ProductDetail v1
    const filteredMembers = productDetail.contents.members.filter((m) => {
      if (memberRoleFilter && m.role !== memberRoleFilter) return false;
      if (memberSearch.trim()) {
        const q = memberSearch.trim().toLowerCase();
        return m.title.toLowerCase().includes(q) || m.role.toLowerCase().includes(q);
      }
      return true;
    });
    const uniqueRoles = Array.from(new Set(productDetail.contents.members.map((m) => m.role)));
    return (
      <div className="page-container">
        <div style={{ marginBottom: 14 }}>
          <Link to="/" className="btn btn-sm"><ArrowLeft size={14} /> Back to Library</Link>
        </div>
        <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 16, flexWrap: 'wrap' }}>
            <div>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
                <span className="badge badge-neutral">{productDetail.product_kind.replace(/_/g, ' ')}</span>
                <span className="badge badge-neutral">{formatFormatLabel(productDetail.format)}</span>
                <span className="badge badge-success">{productDetail.availability_status}</span>
              </div>
              <h1 style={{ margin: '4px 0', fontSize: 22 }}>{productDetail.title}</h1>
              {productDetail.original_publisher && (
                <div style={{ color: 'var(--text-secondary)', fontSize: 13 }}>Publisher: {productDetail.original_publisher}</div>
              )}
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {productDetail.grouping?.group_kind === 'sequence' && (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={deliveryBusy}
                  onClick={() => handlePlanAndDeliver('virtual_sequence')}
                >
                  <Download size={14} /> Download Sequence ({productDetail.contents.total_authorized_members} frames)
                </button>
              )}
              {!isGuest && (
                <button
                  type="button"
                  className={`btn ${productDetail.is_favorite ? 'btn-primary' : ''}`}
                  onClick={async () => {
                    const res = await api<{ is_favorite: boolean }>(`/api/items/${productDetail.item_id}/favorite`, { method: 'POST' });
                    setProductDetail({ ...productDetail, is_favorite: res.is_favorite });
                  }}
                >
                  <Heart size={14} fill={productDetail.is_favorite ? 'currentColor' : 'none'} />
                  {productDetail.is_favorite ? 'Saved' : 'Save'}
                </button>
              )}
            </div>
          </div>

          {productDetail.gallery[0] && (
            <img src={productDetail.gallery[0].url} alt={productDetail.title}
              style={{ maxHeight: 460, objectFit: 'contain', background: 'var(--bg-input)' }} />
          )}
          {!isGuest && collections.length > 0 && (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <select aria-label="Select collection" className="form-select"
                value={selectedCol} onChange={(event) => setSelectedCol(event.target.value)}>
                <option value="">Select collection</option>
                {collections.map((collection) => <option key={collection.id} value={collection.id}>{collection.name}</option>)}
              </select>
              <button className="btn" type="button" disabled={!selectedCol} onClick={addToCol}>
                Add to collection
              </button>
            </div>
          )}

          {productDetail.description && (
            <p style={{ margin: 0, color: 'var(--text-secondary)', whiteSpace: 'pre-wrap' }}>{productDetail.description}</p>
          )}

          {productDetail.grouping && (
            <div style={{ padding: 12, background: 'var(--bg-input)', borderRadius: 'var(--radius-sm)', border: '1px solid var(--border-subtle)' }}>
              <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>Why grouped?</div>
              <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', marginBottom: 8 }}>
                Kind: <strong>{productDetail.grouping.group_kind.replace(/_/g, ' ')}</strong> · State: <strong>{productDetail.grouping.decision}</strong> · Members: <strong>{productDetail.contents.total_authorized_members}</strong>
              </div>
              {user?.role === 'admin' && (
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <button type="button" className="btn btn-sm" onClick={() => handleGroupDecision('keep_together')}>Keep together</button>
                  <button type="button" className="btn btn-sm" onClick={() => handleGroupDecision('show_separately')}>Show separately</button>
                  <button type="button" className="btn btn-sm" onClick={() => handleGroupDecision('ignore')}>Ignore</button>
                  {lastDecisionId && (
                    <button type="button" className="btn btn-sm btn-primary" onClick={handleUndoGroupDecision}>Undo</button>
                  )}
                </div>
              )}
            </div>
          )}

          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
              <h2 style={{ margin: 0, fontSize: 15 }}>Contents ({productDetail.contents.total_authorized_members})</h2>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                <input
                  className="input"
                  style={{ width: 200, padding: '4px 8px', fontSize: 12.5 }}
                  placeholder="Filter members…"
                  value={memberSearch}
                  onChange={(e) => setMemberSearch(e.target.value)}
                />
                {uniqueRoles.length > 1 && (
                  <select className="select" value={memberRoleFilter} onChange={(e) => setMemberRoleFilter(e.target.value)}>
                    <option value="">All roles</option>
                    {uniqueRoles.map((r) => <option key={r} value={r}>{r}</option>)}
                  </select>
                )}
              </div>
            </div>
            <div className="data-table-wrap">
              <table className="data-table">
                <thead>
                  <tr><th>Name</th><th>Role</th><th>Format</th><th>Size</th><th>Action</th></tr>
                </thead>
                <tbody>
                  {filteredMembers.map((m) => (
                    <tr key={`${m.occurrence_id}-${m.role}`}>
                      <td>
                        <Link to={m.asset_id ? `/assets/${m.asset_id}` : `/items/${m.item_id}`}>{m.title}</Link>
                      </td>
                      <td><span className="badge badge-neutral">{m.role}</span></td>
                      <td>{formatFormatLabel(m.format)}</td>
                      <td className="mono">{formatBytes(m.size_bytes)}</td>
                      <td>
                        {m.download_url ? (
                          <a href={m.download_url} className="btn btn-sm"><Download size={12} /> File</a>
                        ) : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    );
  }
  if (!asset) {
    return (
      <div className="page-container empty-state">
        <h1>Asset not found</h1>
        <p>This asset record may have been removed or is unavailable.</p>
        <Link to="/" className="btn btn-primary">Back to Library</Link>
      </div>
    );
  }

  const activeMedia = asset.previews[activeMediaIdx] || null;
  const waveformPreview = asset.previews.find((p) => p.origin === 'derivative_waveform' && p.media_type === 'image') || null;
  const mediaMeta = asset.technical_metadata?.media as Record<string, unknown> | undefined;
  const previewOriginLabels: Record<string, string> = {
    derivative_poster: 'Poster',
    derivative_contact_sheet: 'Contact Sheet',
    derivative_proxy: 'Video Proxy',
    derivative_waveform: 'Waveform',
    derivative_audio: 'Audio Preview',
    derivative_model_thumb: '3D Thumbnail',
    derivative_model_mesh: '3D Interactive Mesh',
    derivative_blender: 'Blender Render',
    derivative_hdri: 'HDRI Preview',
    derivative_texture: 'Texture Preview',
    derivative_font: 'Font Specimen',
    derivative_design: 'Design Composite',
    derivative_vector: 'Safe Vector Preview',
    derivative_document: 'Document Preview',
  };
  const photo = asset.handler_id === 'photography';
  const photoFields = photo ? asset.technical_metadata.photography as Record<string, unknown> | undefined : undefined;
  const photoPreview = photo && asset.photo_role !== 'finished_edit' && asset.photo_role !== 'sidecar'
    ? asset.photo_group?.files.find((file) => (file.role === 'camera_jpeg' || file.role === 'original')
      && file.id !== asset.id && file.primary_preview_url)
    : undefined;
  const photoSpecs: [string, string][] = [
    ['width', 'Original width'], ['height', 'Original height'], ['orientation', 'EXIF orientation'],
    ['make', 'Camera make'], ['model', 'Camera model'], ['lens', 'Lens'],
    ['capture_time', 'Capture time'], ['capture_timezone', 'Capture time zone'],
    ['exposure_seconds', 'Exposure in seconds'], ['f_number', 'Aperture'], ['iso', 'ISO'],
    ['focal_length_mm', 'Focal length in mm'], ['color_space', 'Color space'], ['color_mode', 'Color mode'],
  ];
  const marketplaceLinks = asset.links.filter((l) => !isReferenceMarketplace(l.marketplace));
  const referenceLinks = asset.links.filter((l) => isReferenceMarketplace(l.marketplace));

  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      notify(`Copied ${label} to clipboard`, 'success');
    } catch {
      notify(`Could not copy ${label}`, 'error');
    }
  };

  const toggleFav = async () => {
    try {
      const res = await api<{ is_favorite: boolean }>(`/api/favorites/${asset.id}`, { method: 'POST' });
      setAsset({ ...asset, is_favorite: res.is_favorite });
      notify(res.is_favorite ? 'Added to favorites' : 'Removed from favorites', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to update favorite', 'error');
    }
  };

  const addTag = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tagInput.trim()) return;
    try {
      const t = await api(`/api/assets/${asset.id}/tags`, {
        method: 'POST',
        body: JSON.stringify({ name: tagInput.trim() }),
      });
      if (!asset.tags.some((x) => x.id === t.id)) {
        setAsset({ ...asset, tags: [...asset.tags, t] });
      }
      setTagInput('');
    } catch (err: any) {
      notify(err.message || 'Failed to add tag', 'error');
    }
  };

  const removeTag = async (tagId: string) => {
    try {
      await api(`/api/assets/${asset.id}/tags/${tagId}`, { method: 'DELETE' });
      setAsset({ ...asset, tags: asset.tags.filter((t) => t.id !== tagId) });
    } catch (err: any) {
      notify(err.message || 'Failed to remove tag', 'error');
    }
  };

  const addNote = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!noteInput.trim()) return;
    try {
      const created = await api(`/api/assets/${asset.id}/notes`, {
        method: 'POST',
        body: JSON.stringify({ content: noteInput.trim(), visibility: noteVis }),
      });
      setAsset({ ...asset, notes: [created, ...asset.notes] });
      setNoteInput('');
      notify('Note saved', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to save note', 'error');
    }
  };

  const confirmDeleteNote = async () => {
    if (!noteToDelete) return;
    try {
      await api(`/api/notes/${noteToDelete}`, { method: 'DELETE' });
      setAsset({ ...asset, notes: asset.notes.filter((n) => n.id !== noteToDelete) });
      notify('Note deleted', 'info');
    } catch (err: any) {
      notify(err.message || 'Failed to delete note', 'error');
    } finally {
      setNoteToDelete(null);
    }
  };

  const openEdit = () => {
    setManageOpen(false);
    setEditTitle(asset.title);
    setEditDesc(asset.description);
    setEditPublisher(asset.publisher || '');
    setEditCat(asset.category?.slug || 'miscellaneous');
    setResetMetadataFields([]);
    setEditOpen(true);
  };

  const saveEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    const updates = {
      title: editTitle !== asset.title ? editTitle : undefined,
      description: editDesc !== asset.description ? editDesc : undefined,
      publisher: editPublisher !== (asset.publisher || '') ? editPublisher : undefined,
      category_slug: editCat !== (asset.category?.slug || 'miscellaneous') ? editCat : undefined,
    };
    try {
      const updated = await api<AssetDetail>(`/api/assets/${asset.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          ...updates,
          ...Object.fromEntries(resetMetadataFields.map((field) => [field, undefined])),
          clear_overrides: resetMetadataFields,
        }),
      });
      setAsset({ ...asset, ...updated });
      setEditOpen(false);
      notify('Metadata saved', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to save metadata', 'error');
    }
  };

  const editableMetadata = [
    { field: 'title', override: 'title', label: 'Title' },
    { field: 'category_slug', override: 'category_id', label: 'Category' },
    { field: 'publisher', override: 'publisher', label: 'Publisher' },
    { field: 'description', override: 'description', label: 'Description' },
    { field: 'subcategory', override: 'subcategory', label: 'Subcategory' },
    { field: 'ue_versions', override: 'ue_versions', label: 'Unreal versions' },
  ].filter(({ override }) => asset.manual_override_fields.includes(override));

  const triggerReindex = async () => {
    setManageOpen(false);
    try {
      await api(`/api/assets/${asset.id}/reindex`, { method: 'POST' });
      notify('Reindex job queued', 'info');
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to queue reindex', 'error');
    }
  };

  const triggerEnrich = async () => {
    setManageOpen(false);
    try {
      await api(`/api/assets/${asset.id}/enrich`, { method: 'POST' });
      notify('Metadata enrichment queued', 'info');
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to queue enrichment', 'error');
    }
  };

  const triggerDerivatives = async () => {
    setManageOpen(false);
    try {
      await api(`/api/assets/${asset.id}/derivatives`, { method: 'POST', body: JSON.stringify({}) });
      notify('Preview generation queued', 'info');
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to queue preview generation', 'error');
    }
  };

  const filteredEntries = (manifest?.entries || []).filter(
    (e: any) => !manifestFilter.trim() || e.path.toLowerCase().includes(manifestFilter.toLowerCase())
  );

  const sectionHeadingStyle: React.CSSProperties = {
    margin: '0 0 8px',
    fontSize: 12,
    textTransform: 'uppercase',
    letterSpacing: '0.07em',
    color: 'var(--text-muted)',
    fontWeight: 600,
  };

  return (
    <div className="page-container">
      <div style={{ marginBottom: 16 }}>
        <Link to="/" className="btn btn-sm btn-ghost">
          <ArrowLeft size={14} /> Back to Library
        </Link>
      </div>

      <div className="narrow-asset-heading">
        <h1>{asset.title}</h1>
        {(!photo || !asset.photo_group) && (asset.download_url || asset.versions.some((version) => version.download_url)) && (
          <a className="btn btn-sm" href="#asset-downloads"><Download size={14} /> Downloads</a>
        )}
      </div>
      <div className="detail-grid">
        {/* Left: Media Gallery */}
        <div style={{ minWidth: 0 }}>
          {(() => {
            const fmtLower = (asset.package_format || '').toLowerCase();
            const isVectorMedia =
              activeMedia?.mime_type === 'image/svg+xml' ||
              (fmtLower === 'svg' && activeMedia?.media_type === 'image');
            const hasVideoPreview = asset.previews.some((p) => p.media_type === 'video');
            const hasAudioPreview = asset.previews.some((p) => p.media_type === 'audio');
            const canStreamVideo =
              asset.availability_status === 'available' &&
              STREAMABLE_VIDEO_FORMATS.has(fmtLower) &&
              !hasVideoPreview;
            const canStreamAudio =
              asset.availability_status === 'available' &&
              STREAMABLE_AUDIO_FORMATS.has(fmtLower) &&
              !hasAudioPreview;
            const posterUrl = asset.previews.find((p) => p.media_type === 'image')?.url;

            return (
              <div className={`gallery-stage bg-${backdrop} ${isVectorMedia && vectorZoom === 2 ? 'vector-zoomed' : ''}`}>
                {canStreamVideo && (!activeMedia || activeMedia.origin === 'derivative_poster') ? (
                  <video
                    src={`/api/media/stream/${asset.id}`}
                    poster={posterUrl}
                    controls
                    playsInline
                    preload="metadata"
                  />
                ) : canStreamAudio && !activeMedia ? (
                  <div style={{ width: '100%', padding: 24, display: 'flex', flexDirection: 'column', gap: 14, alignItems: 'center' }}>
                    {waveformPreview && (
                      <img src={waveformPreview.url} alt={`${asset.title} waveform`} style={{ width: '100%', maxHeight: 240, objectFit: 'contain', borderRadius: 'var(--radius-sm)' }} />
                    )}
                    <audio src={`/api/media/stream/${asset.id}`} controls style={{ width: '100%' }} preload="metadata" />
                  </div>
                ) : activeMedia ? (
                  activeMedia.media_type === 'video' ? (
                    <video src={activeMedia.url} controls playsInline />
                  ) : activeMedia.media_type === 'audio' ? (
                    <div style={{ width: '100%', padding: 20, display: 'flex', flexDirection: 'column', gap: 14, alignItems: 'center' }}>
                      {waveformPreview && (
                        <img src={waveformPreview.url} alt={`${asset.title} waveform`} style={{ width: '100%', maxHeight: 240, objectFit: 'contain', borderRadius: 'var(--radius-sm)' }} />
                      )}
                      <audio src={activeMedia.url} controls style={{ width: '100%' }} />
                    </div>
                  ) : activeMedia.media_type === 'model' ? (
                    <ModelViewer url={activeMedia.url} title={asset.title} />
                  ) : (
                    <img
                      src={activeMedia.url}
                      alt={asset.title}
                      className={isVectorMedia ? 'vector-stage-img' : undefined}
                      style={isVectorMedia ? { transform: `scale(${vectorZoom})` } : undefined}
                    />
                  )
                ) : photoPreview ? (
                  <img src={photoPreview.primary_preview_url || undefined} alt={`Preview from ${photoPreview.original_name}`} />
                ) : (
                  <div className="asset-thumb-fallback" style={{ ['--tile-glow' as string]: `${asset.category?.color || '#38bdf8'}30` }}>
                    <FileArchive size={36} color="var(--text-muted)" />
                    <span className="fallback-cat">{asset.category?.name || 'Asset'}</span>
                    <span style={{ fontSize: 18, fontWeight: 600, maxWidth: 420 }}>{asset.title}</span>
                    <span style={{ fontSize: 12, color: 'var(--text-muted)', zIndex: 1 }}>
                      {asset.capabilities?.preview && asset.capabilities.preview !== 'available'
                        ? `Preview status: ${asset.capabilities.preview.replace(/_/g, ' ')}`
                        : photo
                          ? 'No compatible preview is available for this file.'
                          : 'No preview cached yet — enrich from marketplace or add local preview image'}
                    </span>
                  </div>
                )}
              </div>
            );
          })()}
          {!activeMedia && photoPreview && (
            <p className="photo-preview-credit">Preview from {photoPreview.original_name}</p>
          )}

          {activeMedia && (
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 8, gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                Preview {activeMediaIdx + 1} of {asset.previews.length}
                {previewOriginLabels[activeMedia.origin] ? ` · ${previewOriginLabels[activeMedia.origin]}` : ''}
                {asset.previews.length > 1 ? ' · Use ← / → keys' : ''}
              </span>
              {activeMedia.media_type === 'image' && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  {(activeMedia.mime_type === 'image/svg+xml' || (asset.package_format || '').toLowerCase() === 'svg') && (
                    <div style={{ display: 'flex', alignItems: 'center', gap: 4, marginRight: 6 }} role="group" aria-label="Vector zoom">
                      <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Zoom:</span>
                      {([1, 2] as const).map((z) => (
                        <button
                          key={z}
                          type="button"
                          className={`btn btn-sm ${vectorZoom === z ? 'btn-primary' : 'btn-ghost'}`}
                          style={{ minHeight: 26, padding: '2px 8px', fontSize: 11.5 }}
                          aria-pressed={vectorZoom === z}
                          onClick={() => setVectorZoom(z)}
                        >
                          {z === 1 ? 'Fit' : '200%'}
                        </button>
                      ))}
                    </div>
                  )}
                  <div style={{ display: 'flex', alignItems: 'center', gap: 4 }} role="group" aria-label="Preview backdrop">
                    <span style={{ fontSize: 11, color: 'var(--text-muted)', marginRight: 4 }}>Backdrop:</span>
                    {([
                      ['dark', 'Dark'],
                      ['mid', 'Neutral'],
                      ['checker', 'Grid'],
                    ] as [GalleryBackdrop, string][]).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        className={`btn btn-sm ${backdrop === key ? 'btn-primary' : 'btn-ghost'}`}
                        style={{ minHeight: 26, padding: '2px 8px', fontSize: 11.5 }}
                        aria-pressed={backdrop === key}
                        onClick={() => setBackdrop(key)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {asset.previews.length > 1 && (
            <div className="gallery-thumbs">
              {asset.previews.map((p, idx) => (
                <button
                  key={p.id}
                  type="button"
                  aria-label={`View preview ${idx + 1} of ${asset.previews.length}${p.media_type !== 'image' ? ` (${p.media_type})` : ''}`}
                  aria-pressed={idx === activeMediaIdx}
                  className={`gallery-thumb ${idx === activeMediaIdx ? 'active' : ''}`}
                  onClick={() => setActiveMediaIdx(idx)}
                >
                  {p.media_type === 'video' ? (
                    <div style={{ height: '100%', display: 'grid', placeItems: 'center', fontSize: 11, color: 'var(--accent)' }}>
                      VIDEO
                    </div>
                  ) : p.media_type === 'audio' ? (
                    <div style={{ height: '100%', display: 'grid', placeItems: 'center', fontSize: 11, color: '#22d3ee' }}>
                      AUDIO
                    </div>
                  ) : p.media_type === 'model' ? (
                    <div style={{ height: '100%', display: 'grid', placeItems: 'center', fontSize: 11, color: '#a78bfa' }}>
                      3D
                    </div>
                  ) : (
                    <img src={p.url} alt="" />
                  )}
                </button>
              ))}
            </div>
          )}

          {/* Tabs below gallery */}
          <div style={{ marginTop: 24 }}>
            <div className="tabs asset-detail-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'overview'}
                className={`tab-btn ${tab === 'overview' ? 'active' : ''}`}
                onClick={() => setTab('overview')}
              >
                Description &amp; Specs
              </button>
              {productDetail && (productDetail.grouping || productDetail.contents.total_authorized_members > 0 || productDetail.contents.nested_children.length > 0) && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === 'contents'}
                  className={`tab-btn ${tab === 'contents' ? 'active' : ''}`}
                  onClick={() => setTab('contents')}
                >
                  Contents ({productDetail.contents.total_authorized_members})
                </button>
              )}
              {productDetail && productDetail.sources.length > 0 && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === 'sources'}
                  className={`tab-btn ${tab === 'sources' ? 'active' : ''}`}
                  onClick={() => setTab('sources')}
                >
                  Sources ({productDetail.sources.length})
                </button>
              )}
              {!photo && <button
                type="button"
                role="tab"
                aria-selected={tab === 'manifest'}
                className={`tab-btn ${tab === 'manifest' ? 'active' : ''}`}
                onClick={() => setTab('manifest')}
              >
                Package Contents {asset.manifest_entry_count ? `(${asset.manifest_entry_count})` : ''}
              </button>}
              {asset.zip_member_selection && (
                <button type="button" role="tab" aria-selected={tab === 'components'}
                  className={`tab-btn ${tab === 'components' ? 'active' : ''}`} onClick={() => setTab('components')}>
                  ZIP Components
                </button>
              )}
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'notes'}
                className={`tab-btn ${tab === 'notes' ? 'active' : ''}`}
                onClick={() => setTab('notes')}
              >
                Internal Notes ({asset.notes.length})
              </button>
            </div>

            {tab === 'contents' && productDetail && (
              <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <input
                      className="input"
                      style={{ width: 220, padding: '5px 9px', fontSize: 12.5 }}
                      placeholder="Search inside contents…"
                      value={memberSearch}
                      onChange={(e) => setMemberSearch(e.target.value)}
                    />
                    <select className="select" value={memberRoleFilter} onChange={(e) => setMemberRoleFilter(e.target.value)}>
                      <option value="">All roles</option>
                      {Array.from(new Set(productDetail.contents.members.map((m) => m.role))).map((r) => (
                        <option key={r} value={r}>{r}</option>
                      ))}
                    </select>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={deliveryBusy}
                    onClick={() => handlePlanAndDeliver('directory_release')}
                  >
                    <Download size={13} /> Download verified folder
                  </button>
                </div>
                {deliveryPlan && (
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', padding: '8px 10px', background: 'var(--bg-input)', borderRadius: 'var(--radius-sm)' }}>
                    <strong>{deliveryPlan.release_label || deliveryPlan.scope}</strong> · {deliveryPlan.member_count} files · Source size: <span className="mono">{formatBytes(deliveryPlan.source_bytes_total)}</span>
                    {deliveryPlan.blocker_reason && <div style={{ color: '#fcd34d', marginTop: 4 }}>{deliveryPlan.blocker_reason}</div>}
                  </div>
                )}
                {productDetail.grouping && (
                  <div style={{ padding: 10, background: 'var(--bg-input)', borderRadius: 'var(--radius-sm)', border: '1px solid var(--border-subtle)' }}>
                    <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 4 }}>
                      Why grouped? ({productDetail.grouping.group_kind.replace(/_/g, ' ')} · {productDetail.grouping.decision})
                    </div>
                    {user?.role === 'admin' && (
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
                        <button type="button" className="btn btn-sm" onClick={() => handleGroupDecision('keep_together')}>Keep together</button>
                        <button type="button" className="btn btn-sm" onClick={() => handleGroupDecision('show_separately')}>Show separately</button>
                        <button type="button" className="btn btn-sm" onClick={() => handleGroupDecision('ignore')}>Ignore</button>
                        {lastDecisionId && (
                          <button type="button" className="btn btn-sm btn-primary" onClick={handleUndoGroupDecision}>Undo</button>
                        )}
                      </div>
                    )}
                  </div>
                )}
                <div className="data-table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr><th>File</th><th>Role</th><th>Format</th><th>Size</th><th>Action</th></tr>
                    </thead>
                    <tbody>
                      {productDetail.contents.members
                        .filter((m) => (!memberRoleFilter || m.role === memberRoleFilter) && (!memberSearch.trim() || m.title.toLowerCase().includes(memberSearch.trim().toLowerCase())))
                        .map((m) => (
                          <tr key={`${m.occurrence_id}-${m.role}`}>
                            <td>
                              <Link to={m.asset_id ? `/assets/${m.asset_id}` : `/items/${m.item_id}`}>{m.title}</Link>
                            </td>
                            <td><span className="badge badge-neutral">{m.role}</span></td>
                            <td>{formatFormatLabel(m.format)}</td>
                            <td className="mono">{formatBytes(m.size_bytes)}</td>
                            <td>
                              {m.download_url ? (
                                <a href={m.download_url} className="btn btn-sm"><Download size={12} /> File</a>
                              ) : '—'}
                            </td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {tab === 'sources' && productDetail && (
              <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <h2 style={sectionHeadingStyle}>Product Sources &amp; Marketplace References</h2>
                <div className="data-table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr><th>Marketplace</th><th>External ID</th><th>Association</th><th>Fetch Status</th><th>URL</th></tr>
                    </thead>
                    <tbody>
                      {productDetail.sources.map((s) => (
                        <tr key={s.source_id}>
                          <td>{formatMarketplaceLabel(s.provider_key)}</td>
                          <td className="mono" style={{ fontSize: 12 }}>{s.external_id || '—'}</td>
                          <td><span className="badge badge-neutral">{s.association_state.replace(/_/g, ' ')}</span></td>
                          <td><span className="badge badge-neutral">{s.fetch_status.replace(/_/g, ' ')}</span></td>
                          <td>
                            {s.canonical_url ? (
                              <a href={s.canonical_url} target="_blank" rel="noreferrer" className="btn btn-sm">
                                <ExternalLink size={12} /> Open
                              </a>
                            ) : '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {tab === 'overview' && (
              <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
                <div>
                  <h2 style={sectionHeadingStyle}>Description</h2>
                  <p style={{ margin: 0, color: 'var(--text-secondary)', whiteSpace: 'pre-wrap' }}>
                    {asset.description || (photo ? 'No description' : 'No description available yet. Administrators can edit metadata manually or enrich from the original store link.')}
                  </p>
                </div>

                {productDetail && (productDetail.compatibility.detected_local.length > 0 || Boolean(productDetail.compatibility.inferred_local?.length) || productDetail.compatibility.advertised.length > 0) && (
                  <details>
                    <summary style={sectionHeadingStyle}>Compatibility evidence</summary>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      {productDetail.compatibility.detected_local.map((c, idx) => (
                        <span key={`loc-${idx}`} className="badge badge-success" title={c.evidence}>
                          Detected: {c.application}{c.version ? ` ${c.version}` : ''}
                        </span>
                      ))}
                      {productDetail.compatibility.inferred_local?.map((c, idx) => (
                        <span key={`inf-${idx}`} className="badge badge-neutral" title={c.evidence}>
                          Inferred: {c.application}{c.version ? ` ${c.version}` : ''}
                        </span>
                      ))}
                      {productDetail.compatibility.advertised.map((c, idx) => (
                        <span key={`adv-${idx}`} className="badge badge-neutral">
                          Advertised: {c.label || c.application || ''}{c.version ? ` ${c.version}` : ''}
                        </span>
                      ))}
                    </div>
                    {productDetail.compatibility.dependency_status === 'unknown' && (
                      <p className="text-muted">Editor dependencies are unknown.</p>
                    )}
                  </details>
                )}

                <div>
                  <h2 style={sectionHeadingStyle}>Technical Specifications</h2>
                  <div className="data-table-wrap">
                    <table className="data-table">
                      <tbody>
                        <tr><td style={{ color: 'var(--text-muted)', width: 160 }}>Library</td><td>{asset.library_name}</td></tr>
                        <tr><td style={{ color: 'var(--text-muted)' }}>{photo ? 'File format' : 'Package Format'}</td><td>{formatFormatLabel(asset.package_format)}</td></tr>
                        {photoSpecs.filter(([key]) => photoFields?.[key] != null).map(([key, label]) => (
                          <tr key={key}><td style={{ color: 'var(--text-muted)' }}>{label}</td><td>{String(photoFields?.[key])}</td></tr>
                        ))}
                        <tr><td style={{ color: 'var(--text-muted)' }}>Total Size</td><td className="mono">{formatBytes(asset.total_size_bytes)}</td></tr>
                        <tr><td style={{ color: 'var(--text-muted)' }}>File Count</td><td className="mono">{asset.file_count || '—'}</td></tr>
                        <tr><td style={{ color: 'var(--text-muted)' }}>Relative Path</td><td className="mono" style={{ fontSize: 12, overflowWrap: 'anywhere' }}>{asset.relative_path}</td></tr>
                        <tr><td style={{ color: 'var(--text-muted)' }}>Indexed</td><td>{formatDate(asset.indexed_at)}</td></tr>
                        <tr><td style={{ color: 'var(--text-muted)' }}>Enrichment Status</td><td><span className="badge badge-neutral">{asset.enrichment_status}</span></td></tr>
                        {Boolean(asset.technical_metadata?.descriptor_file) && (
                          <tr><td style={{ color: 'var(--text-muted)' }}>Descriptor</td><td className="mono">{String(asset.technical_metadata.descriptor_file)}</td></tr>
                        )}
                        {Boolean(asset.technical_metadata?.version_name) && (
                          <tr><td style={{ color: 'var(--text-muted)' }}>Plugin Version</td><td className="mono">{String(asset.technical_metadata.version_name)}</td></tr>
                        )}
                        {mediaMeta && (
                          <>
                            {mediaMeta.width != null && mediaMeta.height != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Dimensions</td><td className="mono">{String(mediaMeta.width)} × {String(mediaMeta.height)}</td></tr>
                            )}
                            {mediaMeta.duration_seconds != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Duration</td><td className="mono">{String(mediaMeta.duration_seconds)}s</td></tr>
                            )}
                            {mediaMeta.frame_rate != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Frame Rate</td><td className="mono">{String(mediaMeta.frame_rate)} fps</td></tr>
                            )}
                            {mediaMeta.video_codec != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Video Codec</td><td className="mono">{String(mediaMeta.video_codec)}</td></tr>
                            )}
                            {mediaMeta.audio_codec != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Audio Codec</td><td className="mono">{String(mediaMeta.audio_codec)}</td></tr>
                            )}
                            {mediaMeta.channels != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Channels</td><td className="mono">{String(mediaMeta.channels)}</td></tr>
                            )}
                            {mediaMeta.sample_rate != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Sample Rate</td><td className="mono">{String(mediaMeta.sample_rate)} Hz</td></tr>
                            )}
                            {mediaMeta.font_family != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Font Family</td><td>{String(mediaMeta.font_family)}{mediaMeta.font_style ? ` (${String(mediaMeta.font_style)})` : ''}</td></tr>
                            )}
                            {mediaMeta.map_role != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Map Role</td><td><span className="badge badge-neutral">{String(mediaMeta.map_role)}</span></td></tr>
                            )}
                            {mediaMeta.mesh_count != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>3D Structure</td><td className="mono">{String(mediaMeta.mesh_count)} mesh · {String(mediaMeta.node_count ?? 0)} node · {String(mediaMeta.material_count ?? 0)} mat</td></tr>
                            )}
                            {mediaMeta.layer_count != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Layers</td><td className="mono">{String(mediaMeta.layer_count)}</td></tr>
                            )}
                            {mediaMeta.page_count != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Pages</td><td className="mono">{String(mediaMeta.page_count)}</td></tr>
                            )}
                            {mediaMeta.slide_count != null && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Slides</td><td className="mono">{String(mediaMeta.slide_count)}</td></tr>
                            )}
                            {Boolean(mediaMeta.has_macros) && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Safety Notice</td><td><span className="badge badge-danger">Macros flagged (not executed)</span></td></tr>
                            )}
                            {Boolean(mediaMeta.has_active_content) && (
                              <tr><td style={{ color: 'var(--text-muted)' }}>Safety Notice</td><td><span className="badge badge-danger">Active content stripped/flagged</span></td></tr>
                            )}
                            {Boolean(mediaMeta.text_excerpt) && (
                              <tr>
                                <td style={{ color: 'var(--text-muted)', verticalAlign: 'top' }}>Text Excerpt</td>
                                <td style={{ whiteSpace: 'pre-wrap', fontSize: 12, maxHeight: 160, overflowY: 'auto' }}>{String(mediaMeta.text_excerpt).slice(0, 800)}</td>
                              </tr>
                            )}
                          </>
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            )}

            {tab === 'manifest' && (
              <div className="panel">
                <div style={{ display: 'flex', gap: 10, marginBottom: 12, flexWrap: 'wrap' }}>
                  <input
                    className="input"
                    aria-label="Filter files inside package"
                    style={{ flex: 1, minWidth: 180 }}
                    placeholder="Filter files inside package…"
                    value={manifestFilter}
                    onChange={(e) => setManifestFilter(e.target.value)}
                  />
                  <button type="button" className="btn btn-sm" onClick={() => loadManifest(true)} disabled={manifestLoading}>
                    <RefreshCw size={13} /> Refresh
                  </button>
                </div>
                {manifestLoading ? (
                  <div style={{ padding: 24, color: 'var(--text-muted)' }}>Reading package contents…</div>
                ) : manifest?.error ? (
                  <div style={{ color: '#fda4af' }}>{manifest.error}</div>
                ) : filteredEntries.length === 0 ? (
                  <div style={{ color: 'var(--text-muted)' }}>No manifest entries available.</div>
                ) : (
                  <div className="data-table-wrap" style={{ maxHeight: 420, overflowY: 'auto' }}>
                    <table className="data-table" style={{ tableLayout: 'fixed' }}>
                      <thead>
                        <tr><th>Path</th><th style={{ textAlign: 'right', width: 96 }}>Size</th></tr>
                      </thead>
                      <tbody>
                        {filteredEntries.slice(0, 500).map((e: any, idx: number) => (
                          <tr key={idx}>
                            <td className="mono" style={{ fontSize: 12, wordBreak: 'break-word', overflowWrap: 'anywhere' }}>
                              {cleanDisplayText(e.path)}
                            </td>
                            <td className="mono" style={{ textAlign: 'right', whiteSpace: 'nowrap', fontSize: 12 }}>
                              {e.is_dir ? 'DIR' : formatBytes(e.size)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {manifest?.truncated && (
                  <div style={{ marginTop: 8, fontSize: 12, color: 'var(--text-muted)' }}>
                    Showing first entries (total files: {manifest.entry_count}).
                  </div>
                )}
              </div>
            )}

            {tab === 'components' && asset.zip_member_selection && (
              <ZipExportPanel key={`${asset.id}:${zipMember}`} assetId={asset.id} initialQuery={zipMember} />
            )}

            {tab === 'notes' && (
              <div className="panel">
                {!isGuest && (
                  <form onSubmit={addNote} style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 18 }}>
                    <textarea
                      className="textarea"
                      aria-label="New internal note"
                      placeholder="Add production note, shader compatibility tip, or licensing reminder…"
                      value={noteInput}
                      onChange={(e) => setNoteInput(e.target.value)}
                    />
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      <select className="select" aria-label="Note visibility" value={noteVis} onChange={(e) => setNoteVis(e.target.value as any)}>
                        <option value="team">Visible to Team</option>
                        <option value="private">Private (only me)</option>
                        {user?.role === 'admin' && <option value="admin">Admins Only</option>}
                      </select>
                      <button type="submit" className="btn btn-primary btn-sm">Add Note</button>
                    </div>
                  </form>
                )}

                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  {asset.notes.length === 0 && (
                    <div style={{ color: 'var(--text-muted)', fontSize: 13 }}>No notes yet.</div>
                  )}
                  {asset.notes.map((n) => (
                    <div
                      key={n.id}
                      style={{
                        background: 'var(--bg-input)',
                        border: '1px solid var(--border-subtle)',
                        borderRadius: 'var(--radius-sm)',
                        padding: 12,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6, fontSize: 12, color: 'var(--text-muted)', gap: 8 }}>
                        <span>
                          <strong style={{ color: 'var(--text-primary)' }}>{n.author}</strong> · {formatDate(n.created_at)} ·{' '}
                          <span className="badge badge-neutral">{n.visibility}</span>
                        </span>
                        {!isGuest && (user?.role === 'admin' || n.user_id === user?.id) && (
                          <button
                            type="button"
                            className="btn btn-sm btn-ghost btn-icon"
                            aria-label="Delete note"
                            onClick={() => setNoteToDelete(n.id)}
                          >
                            <Trash2 size={13} />
                          </button>
                        )}
                      </div>
                      <div style={{ whiteSpace: 'pre-wrap', fontSize: 13 }}>{n.content}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right: Inspector Rail */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16, minWidth: 0 }}>
          <div className="panel">
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
              {asset.category && (
                <span className="badge badge-neutral">
                  <span className="filter-dot" style={{ background: asset.category.color }} />
                  {asset.category.name}
                </span>
              )}
              {asset.subcategory && <span className="badge badge-neutral">{asset.subcategory}</span>}
              <span className={`badge ${asset.availability_status === 'available' ? 'badge-success' : 'badge-danger'}`}>
                {asset.availability_status}
              </span>
            </div>

            <h1 className="wide-asset-heading" style={{ margin: '6px 0 4px', fontSize: 22, lineHeight: 1.25 }}>{asset.title}</h1>
            <div style={{ color: 'var(--text-secondary)', fontSize: 13, marginBottom: 14, overflowWrap: 'anywhere' }}>
              {asset.publisher ? `By ${asset.publisher}` : asset.original_name}
            </div>
            {asset.handler_id === 'automatic' && (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginBottom: 14 }}>
                {asset.catalog_kind && <span className="badge badge-neutral">{asset.catalog_kind.replace(/_/g, ' ')}</span>}
                <span className="badge badge-neutral">{formatFormatLabel(asset.package_format)}</span>
                {asset.applications?.map(application => (
                  <span key={application} className="badge badge-neutral">{application.replace(/-/g, ' ')}</span>
                ))}
              </div>
            )}

            {asset.ue_versions.length > 0 && (
              <div style={{ marginBottom: 16 }}>
                <div className="text-muted" style={{ fontSize: 12, marginBottom: 4 }}>Unreal compatibility hints</div>
                <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                  {asset.ue_versions.map((v) => (
                    <span key={v} className="ue-pill">UE {v}</span>
                  ))}
                </div>
              </div>
            )}

            {!isGuest && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14, alignItems: 'center' }}>
                <button
                  type="button"
                  className={`btn ${asset.is_favorite ? 'btn-primary' : ''}`}
                  aria-pressed={asset.is_favorite}
                  onClick={toggleFav}
                >
                  <Heart size={14} fill={asset.is_favorite ? 'currentColor' : 'none'} />
                  {photo && asset.photo_group ? 'Favorite file' : asset.is_favorite ? 'Favorited' : 'Favorite'}
                </button>

                        {user?.role === 'admin' && !photo && (
                  <div className="dropdown-wrap" ref={manageRef}>
                    <button
                      type="button"
                      className="btn"
                      aria-expanded={manageOpen}
                      aria-haspopup="menu"
                      onClick={() => setManageOpen((o) => !o)}
                    >
                      <Settings2 size={14} /> Manage <ChevronDown size={13} />
                    </button>
                    {manageOpen && (
                      <div className="dropdown-menu" role="menu">
                        <button type="button" className="dropdown-item" role="menuitem" onClick={openEdit}>
                          <Edit3 size={14} /> Edit Metadata
                        </button>
                        <button type="button" className="dropdown-item" role="menuitem" onClick={triggerReindex}>
                          <RefreshCw size={14} /> Reindex Asset
                        </button>
                        <button type="button" className="dropdown-item" role="menuitem" onClick={triggerDerivatives}>
                          <Sparkles size={14} /> Generate Previews
                        </button>
                        {asset.links.length > 0 && (
                          <button type="button" className="dropdown-item" role="menuitem" onClick={triggerEnrich}>
                            <Sparkles size={14} /> Enrich Metadata
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* Downloads */}
            {(!photo || !asset.photo_group) && <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 14, marginTop: 6 }}>
              <h2 id="asset-downloads" style={sectionHeadingStyle}>Downloads</h2>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {asset.component_bundle_url && (
                  <a href={asset.component_bundle_url} className="btn">
                    <Download size={14} /> Download approved components
                  </a>
                )}
                {photo && asset.download_url && (
                  <a href={asset.download_url} className="btn btn-primary">
                    <Download size={14} /> Download {asset.original_name}
                  </a>
                )}
                {asset.versions.filter((v) => v.download_url).map((v) => {
                  const fmtLabel = formatFormatLabel(v.package_format);
                  const displayLabel =
                    v.label.trim().toUpperCase() === fmtLabel.trim().toUpperCase()
                      ? v.ue_version
                        ? `UE ${v.ue_version} Archive`
                        : 'Download Package'
                      : v.label;
                  return (
                    <a
                      key={v.id}
                      href={v.download_url || undefined}
                      className={`btn ${v.is_primary ? 'btn-primary' : ''}`}
                      style={{ justifyContent: 'space-between', height: 'auto', padding: '9px 12px', gap: 8 }}
                    >
                      <span style={{ display: 'flex', alignItems: 'center', gap: 8, textAlign: 'left', minWidth: 0 }}>
                        <Download size={14} style={{ flexShrink: 0 }} />
                        <span style={{ minWidth: 0 }}>
                          <div style={{ fontWeight: 600, fontSize: 13 }}>{displayLabel}</div>
                          <div style={{ fontSize: 11, opacity: 0.8 }}>
                            {fmtLabel}
                            {v.requires_zip_build ? ' · Verified ZIP' : ''}
                          </div>
                        </span>
                      </span>
                      <span className="mono" style={{ fontSize: 11.5, flexShrink: 0 }}>{formatBytes(v.size_bytes)}</span>
                    </a>
                  );
                })}
                {(asset.download_blocked_reason || asset.versions.some((v) => v.download_blocked_reason)) && (
                  <div
                    role="status"
                    style={{
                      fontSize: 12.5,
                      color: '#fcd34d',
                      background: 'rgba(245, 158, 11, 0.1)',
                      border: '1px solid rgba(245, 158, 11, 0.3)',
                      borderRadius: 'var(--radius-sm)',
                      padding: '8px 10px',
                    }}
                  >
                    {asset.download_blocked_reason ||
                      asset.versions.find((v) => v.download_blocked_reason)?.download_blocked_reason}
                  </div>
                )}
              </div>
            </div>}
            {photo && asset.photo_group && (
              <PhotoGroupPanel group={asset.photo_group} selectedId={asset.id} role={asset.photo_role}
                collections={collections} onChange={loadAsset} />
            )}

            {/* Network Path */}
            {asset.display_path && <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 14, marginTop: 14 }}>
              <h2 style={sectionHeadingStyle}>Source Location</h2>
              <div className="path-box">
                <span style={{ fontSize: 11.5 }}>{asset.display_path}</span>
                <button type="button" className="btn btn-sm" onClick={() => copyText(asset.display_path, 'network path')}>
                  <Copy size={12} /> Copy
                </button>
              </div>
            </div>}

            {/* Marketplace Links */}
            {marketplaceLinks.length > 0 && (
              <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 14, marginTop: 14 }}>
                <h2 style={sectionHeadingStyle}>Marketplace Links</h2>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {marketplaceLinks.map((l) => (
                    <a
                      key={l.id}
                      href={l.url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-sm"
                      style={{ justifyContent: 'space-between' }}
                    >
                      <span style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                        <ExternalLink size={12} /> {formatMarketplaceLabel(l.marketplace)}
                      </span>
                      <span className={`badge ${l.status === 'valid' ? 'badge-success' : l.status === 'broken' ? 'badge-danger' : 'badge-neutral'}`}>
                        {l.status}
                      </span>
                    </a>
                  ))}
                </div>
              </div>
            )}

            {/* Reference Links (Wikipedia, YouTube, GitHub, External) */}
            {referenceLinks.length > 0 && (
              <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 14, marginTop: 14 }}>
                <h2 style={sectionHeadingStyle}>Reference Links</h2>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {referenceLinks.map((l) => (
                    <a
                      key={l.id}
                      href={l.url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-sm"
                      style={{ justifyContent: 'space-between' }}
                    >
                      <span style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                        <ExternalLink size={12} /> {formatMarketplaceLabel(l.marketplace)}
                      </span>
                      <span className={`badge ${l.status === 'valid' ? 'badge-success' : l.status === 'broken' ? 'badge-danger' : 'badge-neutral'}`}>
                        {l.status}
                      </span>
                    </a>
                  ))}
                </div>
              </div>
            )}

            {/* Tags */}
            {(asset.tags.length > 0 || !isGuest) && (
              <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 14, marginTop: 14 }}>
                <h2 style={sectionHeadingStyle}>{photo && asset.photo_group ? 'File tags' : 'Tags'}</h2>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: isGuest ? 0 : 8 }}>
                  {asset.tags.map((t) => (
                    <span key={t.id} className="badge badge-cyan" style={isGuest ? undefined : { paddingRight: 3 }}>
                      #{t.name}
                      {!isGuest && (
                        <button
                          type="button"
                          className="tag-remove-btn"
                          aria-label={`Remove tag ${t.name}`}
                          onClick={() => removeTag(t.id)}
                        >
                          ×
                        </button>
                      )}
                    </span>
                  ))}
                </div>
                {!isGuest && (
                  <form onSubmit={addTag} style={{ display: 'flex', gap: 6 }}>
                    <input
                      className="input"
                      aria-label="Add tag"
                      style={{ flex: 1, minWidth: 0, height: 32, padding: '0 9px' }}
                      placeholder="Add tag…"
                      value={tagInput}
                      onChange={(e) => setTagInput(e.target.value)}
                    />
                    <button type="submit" className="btn btn-sm">Add</button>
                  </form>
                )}
              </div>
            )}

            {/* Collections */}
            {(asset.collections.length > 0 || (!isGuest && collections.length > 0)) && (
              <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 14, marginTop: 14 }}>
                <h2 style={sectionHeadingStyle}>{photo && asset.photo_group ? 'File collections' : 'Collections'}</h2>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, marginBottom: isGuest ? 0 : 8 }}>
                  {asset.collections.map((c) => (
                    <span key={c.id} className="badge badge-accent">{c.name}</span>
                  ))}
                </div>
                {!isGuest && collections.length > 0 && (
                  <div style={{ display: 'flex', gap: 6 }}>
                    <select
                      className="select"
                      aria-label="Select collection"
                      style={{ flex: 1, minWidth: 0, height: 32, padding: '0 8px' }}
                      value={selectedCol}
                      onChange={(e) => setSelectedCol(e.target.value)}
                    >
                      <option value="">Assign to collection…</option>
                      {collections.map((c) => (
                        <option key={c.id} value={c.id}>{c.name} ({c.scope})</option>
                      ))}
                    </select>
                    <button type="button" className="btn btn-sm" onClick={addToCol} disabled={!selectedCol}>
                      <FolderPlus size={12} /> Add
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Related Assets */}
      {asset.related_assets.length > 0 && (
        <div style={{ marginTop: 32 }}>
          <h2 style={{ margin: '0 0 14px', fontSize: 17 }}>Related Assets</h2>
          <div className="asset-grid size-sm">
            {asset.related_assets.map((r) => (
              <Link key={r.id} to={`/assets/${r.id}`} className="asset-card">
                <div className="asset-thumb">
                  {r.primary_preview_url ? (
                    <img src={r.primary_preview_url} alt={r.title} />
                  ) : (
                    <div className="asset-thumb-fallback">
                      <span className="fallback-cat">{r.category?.name}</span>
                    </div>
                  )}
                </div>
                <div className="asset-body">
                  <div className="asset-title">{r.title}</div>
                  <div className="asset-meta">
                    <span>{formatFormatLabel(r.package_format)}</span>
                    <span className="mono">{formatBytes(r.total_size_bytes)}</span>
                  </div>
                </div>
              </Link>
            ))}
          </div>
        </div>
      )}

      <Modal
        open={editOpen}
        onClose={() => setEditOpen(false)}
        title="Edit Asset Metadata"
        footer={
          <>
            <button type="button" className="btn" onClick={() => setEditOpen(false)}>Cancel</button>
            <button type="submit" form="asset-edit-form" className="btn btn-primary">Save Metadata</button>
          </>
        }
      >
        <form id="asset-edit-form" onSubmit={saveEdit} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="edit-title">Title</label>
            <input id="edit-title" className="input" value={editTitle} onChange={(e) => setEditTitle(e.target.value)} required />
          </div>
          <div className="field">
            <label htmlFor="edit-cat">Category</label>
            <select id="edit-cat" className="select" value={editCat} onChange={(e) => setEditCat(e.target.value)}>
              {categories.map((c) => <option key={c.slug} value={c.slug}>{c.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="edit-pub">Publisher</label>
            <input id="edit-pub" className="input" value={editPublisher} onChange={(e) => setEditPublisher(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="edit-desc">Description</label>
            <textarea id="edit-desc" className="textarea" rows={5} value={editDesc} onChange={(e) => setEditDesc(e.target.value)} />
          </div>
          {editableMetadata.length > 0 && (
            <fieldset className="field">
              <legend>Restore catalog values</legend>
              {editableMetadata.map(({ field, label }) => (
                <label key={field}>
                  <input
                    type="checkbox"
                    checked={resetMetadataFields.includes(field)}
                    onChange={(event) => setResetMetadataFields((current) => event.target.checked
                      ? [...current, field]
                      : current.filter((value) => value !== field))}
                  /> {label}
                </label>
              ))}
            </fieldset>
          )}
        </form>
      </Modal>

      <ConfirmDialog
        open={Boolean(noteToDelete)}
        onClose={() => setNoteToDelete(null)}
        onConfirm={confirmDeleteNote}
        title="Delete Note"
        message="Remove this internal note permanently? This does not affect any source files."
        confirmLabel="Delete Note"
        danger
      />
    </div>
  );
};
