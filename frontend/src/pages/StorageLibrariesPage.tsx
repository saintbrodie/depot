import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  Box,
  Camera,
  Check,
  ChevronDown,
  ChevronRight,
  Edit3,
  FolderOpen,
  FolderSync,
  HardDrive,
  Layers,
  Loader2,
  MoreHorizontal,
  Play,
  Plus,
  Power,
  RefreshCw,
  SearchCode,
  Sparkles,
  Trash2,
  Wand2,
} from 'lucide-react';
import { Link } from 'react-router-dom';
import { api, formatBytes, formatRelativeTime } from '../api';
import { useAuth } from '../AuthContext';
import { FolderBrowserModal } from '../components/FolderBrowserModal';
import { formatJobHeadlineMetric, getJobElapsedSeconds, useLiveTick } from '../components/JobProgress';
import { ConfirmDialog, Modal } from '../components/Modal';
import DiscoveryPolicyDialog from '../components/DiscoveryPolicyDialog';
import { BackgroundJob, Library } from '../types';

const TYPE_CARDS = [
  { value: 'automatic', label: 'All Assets', desc: 'Photos, video, 3D, audio & packs', icon: Layers },
  { value: 'unreal', label: 'Unreal Engine', desc: 'UE packs, VaultCache & .uproject', icon: Box },
  { value: 'photography', label: 'Photography', desc: 'RAW, JPEG, PNG & XMP sidecars', icon: Camera },
];

function folderBasename(p: string): string {
  const trimmed = p.replace(/[\\/]+$/, '');
  const parts = trimmed.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || '';
}

const CRON_PRESETS: { label: string; value: string }[] = [
  { label: 'Manual', value: '' },
  { label: 'Daily 2:00 AM', value: '0 2 * * *' },
  { label: 'Every 6 hours', value: '0 */6 * * *' },
  { label: 'Weekly Sun 3 AM', value: '0 3 * * 0' },
];

export const StorageLibrariesPage: React.FC = () => {
  const { notify } = useAuth();
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [activeJobs, setActiveJobs] = useState<BackgroundJob[]>([]);
  useLiveTick(activeJobs.length > 0);
  const prevActiveCountRef = useRef(0);
  const [loading, setLoading] = useState(true);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const menuContainerRef = useRef<HTMLDivElement | null>(null);

  const [addOpen, setAddOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [newNameTouched, setNewNameTouched] = useState(false);
  const [newType, setNewType] = useState('automatic');
  const [newRoot, setNewRoot] = useState('');
  const [newUnc, setNewUnc] = useState('');
  const [newCron, setNewCron] = useState('');
  const [newConc, setNewConc] = useState(4);
  const [newExclusions, setNewExclusions] = useState('');
  const [newAllowSoftware, setNewAllowSoftware] = useState(false);
  const [newExcludeRuntimeDirs, setNewExcludeRuntimeDirs] = useState(true);
  const [newExcludeDirNames, setNewExcludeDirNames] = useState('');
  const [newAutoScan, setNewAutoScan] = useState(true);
  const [addAdvancedOpen, setAddAdvancedOpen] = useState(false);
  const [browseOpen, setBrowseOpen] = useState(false);
  const [addPathStatus, setAddPathStatus] = useState<'idle' | 'checking' | 'ok' | 'error'>('idle');
  const [addPathMsg, setAddPathMsg] = useState('');

  const [editTarget, setEditTarget] = useState<Library | null>(null);
  const [editName, setEditName] = useState('');
  const [editType, setEditType] = useState('unreal');
  const [editUnc, setEditUnc] = useState('');
  const [editCron, setEditCron] = useState('');
  const [editConc, setEditConc] = useState(4);
  const [policyTarget, setPolicyTarget] = useState<Library | null>(null);

  const [deleteTarget, setDeleteTarget] = useState<Library | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const [dryRunReport, setDryRunReport] = useState<any | null>(null);
  const [dryRunBusy, setDryRunBusy] = useState(false);
  const automaticReport = libraries.some(library =>
    library.id === dryRunReport?.library_id && library.library_type === 'automatic');

  const [relocateTarget, setRelocateTarget] = useState<Library | null>(null);
  const [relocPath, setRelocPath] = useState('');
  const [relocUnc, setRelocUnc] = useState('');
  const [relocPreview, setRelocPreview] = useState<any | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api<{ items: Library[] }>('/api/libraries');
      setLibraries(res.items);
    } catch (err: any) {
      notify(err.message || 'Failed loading libraries', 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    load();
  }, [load]);

  // Debounced live folder check inside the simplified Add Library modal
  useEffect(() => {
    if (!addOpen) return;
    const trimmed = newRoot.trim();
    if (!trimmed) {
      setAddPathStatus('idle');
      setAddPathMsg('');
      return;
    }
    const timer = setTimeout(async () => {
      setAddPathStatus('checking');
      try {
        const res = await api<{ accessible: boolean; entry_count?: number; error?: string }>('/api/libraries/test-path', {
          method: 'POST',
          body: JSON.stringify({ root_path: trimmed }),
        });
        if (res.accessible) {
          setAddPathStatus('ok');
          const count = typeof res.entry_count === 'number' ? ` · ${res.entry_count.toLocaleString()} items` : '';
          setAddPathMsg(`Folder accessible${count}`);
        } else {
          setAddPathStatus('error');
          setAddPathMsg(res.error || 'Folder is not accessible');
        }
      } catch (err: any) {
        setAddPathStatus('error');
        setAddPathMsg(err.message || 'Could not check folder');
      }
    }, 350);
    return () => clearTimeout(timer);
  }, [addOpen, newRoot]);

  useEffect(() => {
    if (!openMenuId) return;
    const onClickOutside = (e: MouseEvent) => {
      if (menuContainerRef.current && !menuContainerRef.current.contains(e.target as Node)) {
        setOpenMenuId(null);
      }
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpenMenuId(null);
    };
    document.addEventListener('mousedown', onClickOutside);
    window.addEventListener('keydown', onEsc);
    return () => {
      document.removeEventListener('mousedown', onClickOutside);
      window.removeEventListener('keydown', onEsc);
    };
  }, [openMenuId]);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const poll = async () => {
      try {
        const res = await api<{ active: BackgroundJob[]; recently_finished: BackgroundJob[] }>('/api/jobs/active');
        if (!alive) return;
        const list = res.active || [];
        setActiveJobs(list);
        if (prevActiveCountRef.current > 0 && list.length === 0) {
          load();
        }
        prevActiveCountRef.current = list.length;
        timer = setTimeout(poll, list.length > 0 ? 1200 : 4000);
      } catch {
        if (!alive) return;
        timer = setTimeout(poll, 4000);
      }
    };

    const kick = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(poll, 120);
    };

    poll();
    window.addEventListener('depot:jobs-changed', kick);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      window.removeEventListener('depot:jobs-changed', kick);
    };
  }, [load]);

  const testConn = async (lib: Library) => {
    setOpenMenuId(null);
    try {
      const res = await api(`/api/libraries/${lib.id}/test`, { method: 'POST' });
      notify(
        res.accessible
          ? `${lib.name}: Online (${res.latency_ms}ms, ${res.entry_count} top-level entries)`
          : `${lib.name}: Offline — ${res.error}`,
        res.accessible ? 'success' : 'error'
      );
      load();
    } catch (err: any) {
      notify(err.message || 'Connection test failed', 'error');
    }
  };

  const runDryRun = async (lib: Library) => {
    setOpenMenuId(null);
    setDryRunBusy(true);
    try {
      const rep = await api(`/api/libraries/${lib.id}/dry-run`, {
        method: 'POST',
        body: JSON.stringify({ compute_dir_sizes: false }),
      });
      setDryRunReport({ ...rep, libraryName: lib.name });
    } catch (err: any) {
      notify(err.message || 'Dry-run failed', 'error');
    } finally {
      setDryRunBusy(false);
    }
  };

  const triggerScan = async (lib: Library, force = false) => {
    setOpenMenuId(null);
    const hasBeenScanned = Boolean(lib.last_scan_at) || lib.asset_count > 0;
    try {
      const res = await api<{ job_id: string; already_running?: boolean }>(`/api/libraries/${lib.id}/scan`, {
        method: 'POST',
        body: JSON.stringify({ force }),
      });
      notify(
        res.already_running
          ? `A scan is already running for ${lib.name}`
          : `${force ? 'Full reindex' : hasBeenScanned ? 'Incremental rescan' : 'Initial scan'} started for ${lib.name}`,
        res.already_running ? 'info' : 'success'
      );
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to start scan', 'error');
    }
  };

  const triggerEnrich = async (lib: Library, onlyPending = true) => {
    setOpenMenuId(null);
    try {
      const res = await api<{ job_id: string; already_running?: boolean }>(`/api/libraries/${lib.id}/enrich`, {
        method: 'POST',
        body: JSON.stringify({ only_pending: onlyPending }),
      });
      notify(
        res.already_running
          ? `Enrichment is already running for ${lib.name}`
          : `${onlyPending ? 'Enriching un-enriched assets' : 'Re-enriching all assets'} in ${lib.name}`,
        res.already_running ? 'info' : 'success'
      );
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to start enrichment', 'error');
    }
  };

  const cancelJob = async (jobId: string) => {
    try {
      await api(`/api/admin/jobs/${jobId}/cancel`, { method: 'POST' });
      notify('Cancellation requested', 'info');
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Failed to cancel job', 'error');
    }
  };

  const toggleEnabled = async (lib: Library) => {
    setOpenMenuId(null);
    try {
      await api(`/api/libraries/${lib.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: !lib.enabled }),
      });
      notify(`${lib.name} ${lib.enabled ? 'disabled' : 'enabled'}`, 'info');
      load();
    } catch (err: any) {
      notify(err.message || 'Failed updating library status', 'error');
    }
  };

  const createLibrary = async (e: React.FormEvent) => {
    e.preventDefault();
    const shouldScan = newAutoScan;
    try {
      await api('/api/libraries', {
        method: 'POST',
        body: JSON.stringify({
          name: newName,
          library_type: newType,
          root_path: newRoot,
          unc_path: newUnc || null,
          access_mode: 'read_only',
          enabled: true,
          scan_schedule_cron: newCron || null,
          scan_concurrency: newConc,
          auto_scan: shouldScan,
          discovery_config: newType === 'automatic' ? {
            exclude_paths: newExclusions.split(/\r?\n/).map(path => path.trim()).filter(Boolean),
            allow_software: newAllowSoftware,
            exclude_runtime_dirs: newExcludeRuntimeDirs,
            exclude_dir_names: newExcludeDirNames.split(',').map(s => s.trim()).filter(Boolean),
          } : undefined,
        }),
      });
      setAddOpen(false);
      setNewName('');
      setNewNameTouched(false);
      setNewType('automatic');
      setNewRoot('');
      setNewUnc('');
      setNewCron('');
      setNewExclusions('');
      setNewAllowSoftware(false);
      setNewExcludeDirNames('');
      setNewAutoScan(true);
      setAddAdvancedOpen(false);
      setAddPathStatus('idle');
      setAddPathMsg('');
      load();
      if (shouldScan) {
        window.dispatchEvent(new Event('depot:jobs-changed'));
      }
      notify(shouldScan ? 'Library added — initial scan started' : 'Library added', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed creating library', 'error');
    }
  };

  const openEditLibrary = (lib: Library) => {
    setOpenMenuId(null);
    setEditTarget(lib);
    setEditName(lib.name);
    setEditType(lib.library_type);
    setEditUnc(lib.unc_path || '');
    setEditCron(lib.scan_schedule_cron || '');
    setEditConc(lib.scan_concurrency);
  };

  const saveEditLibrary = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTarget) return;
    try {
      await api(`/api/libraries/${editTarget.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: editName,
          library_type: editType,
          unc_path: editUnc || null,
          scan_schedule_cron: editCron || null,
          scan_concurrency: editConc,
        }),
      });
      setEditTarget(null);
      load();
      notify('Library settings updated', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed updating library', 'error');
    }
  };

  const confirmDeleteLibrary = async () => {
    if (!deleteTarget) return;
    setDeleteBusy(true);
    try {
      await api(`/api/libraries/${deleteTarget.id}`, { method: 'DELETE' });
      notify(`Removed connection "${deleteTarget.name}" (source files untouched)`, 'info');
      setDeleteTarget(null);
      load();
    } catch (err: any) {
      notify(err.message || 'Failed removing library', 'error');
    } finally {
      setDeleteBusy(false);
    }
  };

  const previewRelocate = async () => {
    if (!relocateTarget || !relocPath.trim()) return;
    try {
      const res = await api(`/api/libraries/${relocateTarget.id}/relocate/preview`, {
        method: 'POST',
        body: JSON.stringify({ new_root_path: relocPath.trim() }),
      });
      setRelocPreview(res);
    } catch (err: any) {
      notify(err.message || 'Relocation preview failed', 'error');
    }
  };

  const applyRelocate = async () => {
    if (!relocateTarget || !relocPath.trim()) return;
    try {
      const res = await api(`/api/libraries/${relocateTarget.id}/relocate/apply`, {
        method: 'POST',
        body: JSON.stringify({ new_root_path: relocPath.trim(), new_unc_path: relocUnc.trim() || null }),
      });
      notify(`Relocated! Preserved ${res.matched_count} matched assets, tags & collections.`, 'success');
      setRelocateTarget(null);
      setRelocPreview(null);
      load();
    } catch (err: any) {
      notify(err.message || 'Relocation failed', 'error');
    }
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Storage &amp; Libraries</h1>
          <p className="page-subtitle">
            Connect folders, drives, and network shares to browse and search in Depot.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Link to="/setup" className="btn">
            <Wand2 size={15} /> Setup Wizard
          </Link>
          <button type="button" className="btn btn-primary" onClick={() => setAddOpen(true)}>
            <Plus size={15} /> Add Library
          </button>
        </div>
      </div>

      {loading ? (
        <div className="panel empty-state">Loading configured libraries…</div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {libraries.map((lib) => {
            const libJobs = activeJobs.filter((j) => j.library_id === lib.id);
            const isScanning = libJobs.some((j) => j.job_type === 'scan_library');
            const isEnriching = libJobs.some((j) => j.job_type === 'enrich_library');
            const menuOpen = openMenuId === lib.id;
            return (
              <div key={lib.id} className="panel">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 14, flexWrap: 'wrap' }}>
                  <div style={{ minWidth: 0, flex: '1 1 320px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6, flexWrap: 'wrap' }}>
                      <HardDrive size={18} color="var(--accent)" />
                      <h2 style={{ margin: 0, fontSize: 18 }}>{lib.name}</h2>
                      <span className="badge badge-neutral">{lib.library_type}</span>
                      <span
                        className={`badge ${
                          lib.health_status === 'online'
                            ? 'badge-success'
                            : lib.health_status === 'offline'
                            ? 'badge-danger'
                            : 'badge-neutral'
                        }`}
                      >
                        {lib.health_status}
                      </span>
                      {!lib.enabled && <span className="badge badge-neutral">Disabled</span>}
                    </div>
                    <div className="mono" style={{ fontSize: 12.5, color: 'var(--text-secondary)', overflowWrap: 'anywhere' }}>
                      Root: {lib.root_path}
                      {lib.unc_path ? `  ·  UNC: ${lib.unc_path}` : ''}
                    </div>
                    <div className="mono" style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
                      ID: {lib.id}
                    </div>
                    {lib.last_error && (
                      <div style={{ marginTop: 6, fontSize: 12, color: '#fda4af' }}>{lib.last_error}</div>
                    )}
                  </div>

                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    {(() => {
                      const hasBeenScanned = Boolean(lib.last_scan_at) || lib.asset_count > 0;
                      return (
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() => triggerScan(lib, false)}
                          disabled={isScanning}
                          title={
                            hasBeenScanned
                              ? 'Incremental rescan — only reads new or modified files'
                              : 'Scan library to discover and index assets'
                          }
                        >
                          {isScanning ? <Loader2 size={13} className="spin" /> : <Play size={13} />}
                          {isScanning ? 'Scanning…' : hasBeenScanned ? 'Rescan' : 'Scan'}
                        </button>
                      );
                    })()}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => triggerEnrich(lib, true)}
                      disabled={isEnriching}
                      title="Fetch missing previews, descriptions, publishers, and tags for un-enriched assets"
                    >
                      {isEnriching ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                      {isEnriching ? 'Enriching…' : 'Enrich'}
                    </button>

                    <div
                      className="dropdown-wrap"
                      ref={menuOpen ? menuContainerRef : undefined}
                    >
                      <button
                        type="button"
                        className="btn btn-sm"
                        aria-expanded={menuOpen}
                        aria-haspopup="menu"
                        aria-label={`More actions for ${lib.name}`}
                        onClick={() => setOpenMenuId(menuOpen ? null : lib.id)}
                      >
                        <MoreHorizontal size={14} /> More <ChevronDown size={13} />
                      </button>
                      {menuOpen && (
                        <div className="dropdown-menu" role="menu" style={{ minWidth: 225 }}>
                          <button type="button" className="dropdown-item" role="menuitem" onClick={() => testConn(lib)}>
                            <Activity size={14} /> Test Connection
                          </button>
                          <button
                            type="button"
                            className="dropdown-item"
                            role="menuitem"
                            disabled={dryRunBusy}
                            onClick={() => runDryRun(lib)}
                          >
                            <SearchCode size={14} /> {dryRunBusy ? 'Inspecting…' : 'Dry-Run Discovery'}
                          </button>
                          <button
                            type="button"
                            className="dropdown-item"
                            role="menuitem"
                            disabled={isScanning}
                            onClick={() => triggerScan(lib, true)}
                          >
                            <RefreshCw size={14} /> Full Reindex (Force)
                          </button>
                          <button
                            type="button"
                            className="dropdown-item"
                            role="menuitem"
                            disabled={isEnriching}
                            onClick={() => triggerEnrich(lib, false)}
                          >
                            <Sparkles size={14} /> Re-enrich All Assets
                          </button>
                          <div className="dropdown-divider" />
                          <button type="button" className="dropdown-item" role="menuitem" onClick={() => openEditLibrary(lib)}>
                            <Edit3 size={14} /> Edit Settings
                          </button>
                          <button type="button" className="dropdown-item" role="menuitem" onClick={() => {
                            setOpenMenuId(null);
                            setPolicyTarget(lib);
                          }}>
                            <SearchCode size={14} /> Automatic Discovery Policy
                          </button>
                          <button
                            type="button"
                            className="dropdown-item"
                            role="menuitem"
                            onClick={() => {
                              setOpenMenuId(null);
                              setRelocateTarget(lib);
                              setRelocPath(lib.root_path);
                              setRelocUnc(lib.unc_path || '');
                              setRelocPreview(null);
                            }}
                          >
                            <FolderSync size={14} /> Relocate Root Path
                          </button>
                          <button type="button" className="dropdown-item" role="menuitem" onClick={() => toggleEnabled(lib)}>
                            <Power size={14} /> {lib.enabled ? 'Disable Library' : 'Enable Library'}
                          </button>
                          <div className="dropdown-divider" />
                          <button
                            type="button"
                            className="dropdown-item danger"
                            role="menuitem"
                            onClick={() => {
                              setOpenMenuId(null);
                              setDeleteTarget(lib);
                            }}
                          >
                            <Trash2 size={14} /> Remove Connection
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {libJobs.map((job) => {
                  const indeterminate = !job.progress_total || job.progress_total <= 0;
                  const pct =
                    job.percent ??
                    (indeterminate ? 0 : Math.min(100, Math.round((job.progress_current / job.progress_total) * 100)));
                  const currentPath = job.progress_details?.current_path;
                  return (
                    <div key={job.id} className="job-inline-panel">
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, flex: '1 1 260px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, flexWrap: 'wrap' }}>
                            <Loader2 size={14} className="spin" color="#fbbf24" style={{ flexShrink: 0 }} />
                            <strong>{job.job_type === 'scan_library' ? 'Library Scan' : 'Metadata Enrichment'}</strong>
                            <span style={{ color: 'var(--text-secondary)' }}>{job.stage}</span>
                          </div>
                          {currentPath && (
                            <div
                              className="mono"
                              title={currentPath}
                              style={{
                                fontSize: 11.5,
                                color: 'var(--text-muted)',
                                paddingLeft: 22,
                                overflow: 'hidden',
                                textOverflow: 'ellipsis',
                                whiteSpace: 'nowrap',
                              }}
                            >
                              ↳ {currentPath}
                            </div>
                          )}
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                          <span className="mono" style={{ fontSize: 12, color: 'var(--accent-hover)' }}>
                            {formatJobHeadlineMetric(job, getJobElapsedSeconds(job))}
                          </span>
                          <button type="button" className="btn btn-sm btn-danger" onClick={() => cancelJob(job.id)}>
                            Cancel
                          </button>
                        </div>
                      </div>
                      <div className="progress-track">
                        <div
                          className={`progress-fill ${indeterminate ? 'indeterminate' : ''}`}
                          style={indeterminate ? undefined : { width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
                    gap: 12,
                    marginTop: 16,
                    paddingTop: 14,
                    borderTop: '1px solid var(--border-subtle)',
                    fontSize: 12.5,
                  }}
                >
                  <div>
                    <div style={{ color: 'var(--text-muted)' }}>Indexed Assets</div>
                    <div className="mono" style={{ fontWeight: 600, fontSize: 16 }}>{lib.asset_count.toLocaleString()}</div>
                  </div>
                  <div>
                    <div style={{ color: 'var(--text-muted)' }}>Indexed Size</div>
                    <div className="mono" style={{ fontWeight: 600, fontSize: 15 }}>{formatBytes(lib.total_size_bytes)}</div>
                  </div>
                  <div>
                    <div style={{ color: 'var(--text-muted)' }}>Last Scan</div>
                    <div>{formatRelativeTime(lib.last_scan_at)}</div>
                  </div>
                  <div>
                    <div style={{ color: 'var(--text-muted)' }}>Schedule</div>
                    <div className="mono">{lib.scan_schedule_cron || 'Manual'}</div>
                  </div>
                  <div>
                    <div style={{ color: 'var(--text-muted)' }}>Concurrency</div>
                    <div className="mono">{lib.scan_concurrency} workers</div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Add Library Modal */}
      <Modal
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add Library"
        maxWidth={540}
        footer={
          <>
            <span style={{ fontSize: 12, color: 'var(--text-muted)', marginRight: 'auto' }}>
              Original files are never modified.
            </span>
            <button type="button" className="btn" onClick={() => setAddOpen(false)}>Cancel</button>
            <button type="submit" form="add-lib-form" className="btn btn-primary">
              {newAutoScan ? 'Add & Scan' : 'Add Library'}
            </button>
          </>
        }
      >
        <form id="add-lib-form" onSubmit={createLibrary} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div className="field">
            <label htmlFor="add-lib-root">Folder</label>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                id="add-lib-root"
                className="input mono"
                style={{ flex: 1, minWidth: 0 }}
                placeholder="Choose a folder or paste a path…"
                value={newRoot}
                onChange={(e) => {
                  const val = e.target.value;
                  setNewRoot(val);
                  if (!newNameTouched) setNewName(folderBasename(val));
                }}
                required
              />
              <button type="button" className="btn" onClick={() => setBrowseOpen(true)} style={{ flexShrink: 0 }}>
                <FolderOpen size={15} /> Browse…
              </button>
            </div>
            {addPathStatus === 'checking' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
                <Loader2 size={12} className="spin" /> Checking folder…
              </div>
            )}
            {addPathStatus === 'ok' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: '#6ee7b7', marginTop: 4 }}>
                <Check size={12} /> {addPathMsg}
              </div>
            )}
            {addPathStatus === 'error' && (
              <div style={{ fontSize: 12, color: '#fda4af', marginTop: 4 }}>{addPathMsg}</div>
            )}
          </div>

          <div className="field">
            <label htmlFor="add-lib-name">Name</label>
            <input
              id="add-lib-name"
              className="input"
              placeholder="e.g. Studio Assets, Photos, Footage"
              value={newName}
              onChange={(e) => {
                setNewNameTouched(true);
                setNewName(e.target.value);
              }}
              required
            />
          </div>

          <div className="field">
            <label>Library Type</label>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 8 }}>
              {TYPE_CARDS.map((card) => {
                const Icon = card.icon;
                const active = newType === card.value;
                return (
                  <button
                    key={card.value}
                    type="button"
                    onClick={() => setNewType(card.value)}
                    style={{
                      textAlign: 'left',
                      padding: '10px 11px',
                      borderRadius: 'var(--radius-sm)',
                      border: `1px solid ${active ? 'var(--accent)' : 'var(--border-subtle)'}`,
                      background: active ? 'var(--accent-soft)' : 'var(--bg-input)',
                      color: 'var(--text-primary)',
                      cursor: 'pointer',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, fontWeight: 600, marginBottom: 2 }}>
                      <Icon size={14} color={active ? 'var(--accent)' : 'var(--text-secondary)'} /> {card.label}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--text-muted)', lineHeight: 1.3 }}>{card.desc}</div>
                  </button>
                );
              })}
            </div>
          </div>

          <label
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              fontSize: 13,
              color: 'var(--text-primary)',
              cursor: 'pointer',
              userSelect: 'none',
            }}
          >
            <input
              type="checkbox"
              checked={newAutoScan}
              onChange={(e) => setNewAutoScan(e.target.checked)}
            />
            Start scanning immediately after adding
          </label>

          <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 10 }}>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ paddingLeft: 0, color: 'var(--text-secondary)' }}
              onClick={() => setAddAdvancedOpen((v) => !v)}
            >
              {addAdvancedOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              Advanced options
            </button>

            {addAdvancedOpen && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 10 }}>
                <div className="field">
                  <label htmlFor="add-lib-type">Discovery mode (override)</label>
                  <select id="add-lib-type" className="select" value={newType} onChange={(e) => setNewType(e.target.value)}>
                    <option value="automatic">All Assets (automatic discovery)</option>
                    <option value="unreal">Unreal Engine</option>
                    <option value="photography">Photography &amp; Images</option>
                    <option value="mixed">Mixed Assets</option>
                    <option value="3d">3D / Blender</option>
                    <option value="textures">Textures</option>
                    <option value="footage">Stock Footage / B-Roll</option>
                    <option value="audio">Audio / SFX / Music</option>
                    <option value="fonts">Fonts</option>
                    <option value="other">Other</option>
                  </select>
                </div>
                {newType === 'automatic' && (
                  <>
                    <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--text-secondary)', cursor: 'pointer' }}>
                      <input type="checkbox" checked={newExcludeRuntimeDirs}
                        onChange={event => setNewExcludeRuntimeDirs(event.target.checked)} />
                      Exclude dev &amp; runtime folders (__pycache__, node_modules, .venv, caches)
                    </label>
                    <div className="field">
                      <label htmlFor="add-lib-exclusions">Excluded subfolders</label>
                      <textarea id="add-lib-exclusions" className="textarea mono" rows={2}
                        placeholder="One relative folder path per line" value={newExclusions}
                        onChange={event => setNewExclusions(event.target.value)} />
                    </div>
                    <div className="field">
                      <label htmlFor="add-lib-exclude-names">Extra excluded folder names (comma-separated)</label>
                      <input id="add-lib-exclude-names" className="input mono" placeholder="e.g. build, dist, target"
                        value={newExcludeDirNames} onChange={event => setNewExcludeDirNames(event.target.value)} />
                    </div>
                    <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--text-secondary)', cursor: 'pointer' }}>
                      <input type="checkbox" checked={newAllowSoftware}
                        onChange={event => setNewAllowSoftware(event.target.checked)} />
                      Include installers and plugins in inventory
                    </label>
                  </>
                )}
                <div className="field">
                  <label htmlFor="add-lib-unc">Network share (UNC) path (optional)</label>
                  <input id="add-lib-unc" className="input mono" placeholder="\\fileserver\Assets\Textures" value={newUnc} onChange={(e) => setNewUnc(e.target.value)} />
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 120px', gap: 10 }}>
                  <div className="field">
                    <label htmlFor="add-lib-cron">Scan schedule (cron, optional)</label>
                    <input id="add-lib-cron" className="input mono" placeholder="0 2 * * *" value={newCron} onChange={(e) => setNewCron(e.target.value)} />
                  </div>
                  <div className="field">
                    <label htmlFor="add-lib-conc">Workers</label>
                    <input id="add-lib-conc" className="input" type="number" min={1} max={16} value={newConc} onChange={(e) => setNewConc(Number(e.target.value))} />
                  </div>
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {CRON_PRESETS.map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      className={`badge ${newCron === p.value ? 'badge-accent' : 'badge-neutral'}`}
                      style={{ cursor: 'pointer', minHeight: 26, padding: '3px 9px' }}
                      onClick={() => setNewCron(p.value)}
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </form>
      </Modal>

      <FolderBrowserModal
        open={browseOpen}
        initialPath={newRoot}
        onClose={() => setBrowseOpen(false)}
        onSelect={(selected) => {
          setNewRoot(selected);
          if (!newNameTouched || !newName.trim()) {
            const base = folderBasename(selected);
            if (base) setNewName(base);
          }
        }}
      />

      {/* Edit Library Modal */}
      <Modal
        open={Boolean(editTarget)}
        onClose={() => setEditTarget(null)}
        title={`Edit Library — ${editTarget?.name || ''}`}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setEditTarget(null)}>Cancel</button>
            <button type="submit" form="edit-lib-form" className="btn btn-primary">Save Settings</button>
          </>
        }
      >
        <form id="edit-lib-form" onSubmit={saveEditLibrary} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="edit-lib-name">Library Name</label>
            <input id="edit-lib-name" className="input" value={editName} onChange={(e) => setEditName(e.target.value)} required />
          </div>
          <div className="field">
            <label htmlFor="edit-lib-type">Discovery mode</label>
            <select id="edit-lib-type" className="select" value={editType} disabled={editTarget?.library_type === 'automatic'}
              onChange={(e) => setEditType(e.target.value)}>
              {editType === 'automatic' && <option value="automatic">Automatic mixed discovery</option>}
              <option value="unreal">Unreal Engine</option>
              <option value="photography">Photography &amp; Images</option>
              <option value="mixed">Mixed Assets</option>
              <option value="3d">3D / Blender</option>
              <option value="textures">Textures</option>
              <option value="footage">Stock Footage / B-Roll</option>
              <option value="audio">Audio / SFX / Music</option>
              <option value="fonts">Fonts</option>
              <option value="other">Other</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="edit-lib-unc">Preferred UNC Path (optional)</label>
            <input id="edit-lib-unc" className="input mono" placeholder="\\fileserver\Assets\Unreal" value={editUnc} onChange={(e) => setEditUnc(e.target.value)} />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 120px', gap: 10 }}>
            <div className="field">
              <label htmlFor="edit-lib-cron">Scan Schedule (cron, optional)</label>
              <input id="edit-lib-cron" className="input mono" placeholder="0 2 * * *" value={editCron} onChange={(e) => setEditCron(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="edit-lib-conc">Concurrency</label>
              <input id="edit-lib-conc" className="input" type="number" min={1} max={16} value={editConc} onChange={(e) => setEditConc(Number(e.target.value))} />
            </div>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {CRON_PRESETS.map((p) => (
              <button
                key={p.label}
                type="button"
                className={`badge ${editCron === p.value ? 'badge-accent' : 'badge-neutral'}`}
                style={{ cursor: 'pointer', minHeight: 26, padding: '3px 9px' }}
                onClick={() => setEditCron(p.value)}
              >
                {p.label}
              </button>
            ))}
          </div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
            To change the root directory while preserving all asset IDs, tags, and collections, use <strong>Relocate Root Path</strong> from the More menu.
          </div>
        </form>
      </Modal>

      {policyTarget && <DiscoveryPolicyDialog key={policyTarget.id} library={policyTarget}
        onClose={() => setPolicyTarget(null)} onApply={() => {
          setPolicyTarget(null);
          load();
          notify('Discovery policy updated', 'success');
        }} />}

      {/* Dry-Run Modal */}
      <Modal
        open={Boolean(dryRunReport)}
        onClose={() => setDryRunReport(null)}
        title={`Dry-Run Discovery Report — ${dryRunReport?.libraryName || ''}`}
        wide
        footer={
          <>
            <button type="button" className="btn" onClick={() => setDryRunReport(null)}>Close</button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                const lib = libraries.find((l) => l.id === dryRunReport?.library_id);
                if (lib) triggerScan(lib, false);
                setDryRunReport(null);
              }}
            >
              Proceed to Full Index Scan
            </button>
          </>
        }
      >
        {dryRunReport && (
          <>
            <div className="kpi-grid">
              <div className="kpi-card">
                <div className="kpi-label">Assets Discovered</div>
                <div className="kpi-value">{dryRunReport.total_assets}</div>
                <div className="kpi-sub">{dryRunReport.elapsed_ms}ms preview scan</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">Versions Detected</div>
                <div className="kpi-value">{dryRunReport.total_versions}</div>
              </div>
              {automaticReport ? (
                <div className="kpi-card">
                  <div className="kpi-label">Excluded Paths</div>
                  <div className="kpi-value">{dryRunReport.coverage?.exclusions?.length ?? 0}</div>
                  <div className="kpi-sub">{dryRunReport.coverage?.status} coverage</div>
                </div>
              ) : (
                <div className="kpi-card">
                  <div className="kpi-label">Marketplace Links</div>
                  <div className="kpi-value">{dryRunReport.links_found}</div>
                  <div className="kpi-sub">{dryRunReport.suspected_dead_links} suspected dead</div>
                </div>
              )}
              <div className="kpi-card">
                <div className="kpi-label">Local Previews / Descriptors</div>
                <div className="kpi-value">{dryRunReport.assets_with_local_previews}</div>
                <div className="kpi-sub">{dryRunReport.assets_with_descriptors} .uproject/.uplugin</div>
              </div>
            </div>

            <div className="data-table-wrap" style={{ maxHeight: 360, overflowY: 'auto' }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Asset</th>
                    <th>{automaticReport ? 'Asset kind' : 'Category'}</th>
                    <th>Format</th>
                    <th>UE</th>
                    <th>Versions</th>
                    <th>Links</th>
                  </tr>
                </thead>
                <tbody>
                  {dryRunReport.sample_assets.map((a: any, i: number) => (
                    <tr key={i}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{a.title}</div>
                        <div className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>{a.relative_path}</div>
                        {a.reason && <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{a.reason.replace(/_/g, ' ')}</div>}
                      </td>
                      <td><span className="badge badge-neutral">{automaticReport ? a.kind?.replace(/_/g, ' ') : a.category}</span></td>
                      <td>{a.package_format}</td>
                      <td className="mono" style={{ fontSize: 11 }}>{(a.ue_versions || []).join(', ')}</td>
                      <td className="mono">{a.version_count}</td>
                      <td className="mono">{a.link_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {(dryRunReport.relationships?.length > 0 || dryRunReport.photo_relationships?.length > 0) && (
              <section className="photo-group-panel">
                <h2>Proposed relationships</h2>
                <ul className="photo-files">
                  {(dryRunReport.relationships?.length > 0
                    ? dryRunReport.relationships
                    : dryRunReport.photo_relationships
                  ).map((link: {
                    parent_key: string; child_key: string; role: string; decision: string; evidence: string;
                  }) => (
                    <li key={`${link.parent_key}/${link.child_key}/${link.role}`}>
                      <div>
                        {link.child_key}
                        <span>{link.parent_key} · {link.role.replace(/_/g, ' ')} · {link.evidence}</span>
                      </div>
                      <span className="badge badge-neutral">{link.decision === 'accepted' ? 'Automatic' : 'Review'}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </>
        )}
      </Modal>

      {/* Relocation Modal */}
      <Modal
        open={Boolean(relocateTarget)}
        onClose={() => setRelocateTarget(null)}
        title={`Relocate Library — ${relocateTarget?.name || ''}`}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setRelocateTarget(null)}>Cancel</button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!relocPreview?.accessible}
              onClick={applyRelocate}
            >
              Apply Relocation
            </button>
          </>
        }
      >
        {relocateTarget && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--text-secondary)' }}>
              Relocating updates the library root path while preserving <strong>all asset IDs, tags, collections, cached previews, favorites, notes, and download history</strong>.
            </p>
            <div className="field">
              <label>Current Root Path</label>
              <div className="path-box">{relocateTarget.root_path}</div>
            </div>
            <div className="field">
              <label htmlFor="reloc-new-root">New Root Path</label>
              <input id="reloc-new-root" className="input mono" value={relocPath} onChange={(e) => setRelocPath(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="reloc-new-unc">New UNC Path (optional)</label>
              <input id="reloc-new-unc" className="input mono" value={relocUnc} onChange={(e) => setRelocUnc(e.target.value)} />
            </div>
            <button type="button" className="btn" onClick={previewRelocate}>
              Verify &amp; Preview Reconciliation
            </button>

            {relocPreview && (
              <div className="panel" style={{ background: 'var(--bg-input)', display: 'flex', flexDirection: 'column', gap: 12 }}>
                {!relocPreview.accessible ? (
                  <div style={{ color: '#fda4af' }}>{relocPreview.error}</div>
                ) : (
                  <>
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 10 }}>
                      <div>
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>Matched</div>
                        <div className="mono" style={{ fontSize: 22, fontWeight: 700, color: '#6ee7b7' }}>{relocPreview.matched_count}</div>
                      </div>
                      <div>
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>Missing</div>
                        <div className="mono" style={{ fontSize: 22, fontWeight: 700, color: '#fda4af' }}>{relocPreview.missing_count}</div>
                      </div>
                      <div>
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>New Files</div>
                        <div className="mono" style={{ fontSize: 22, fontWeight: 700, color: '#7dd3fc' }}>{relocPreview.new_count}</div>
                      </div>
                    </div>

                    {Array.isArray(relocPreview.missing_samples) && relocPreview.missing_samples.length > 0 && (
                      <div>
                        <div style={{ fontSize: 12, fontWeight: 600, color: '#fda4af', marginBottom: 4 }}>
                          Missing from new root ({relocPreview.missing_samples.length} shown)
                        </div>
                        <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-secondary)', maxHeight: 110, overflowY: 'auto', padding: '6px 8px', background: 'var(--bg-surface)', borderRadius: 'var(--radius-sm)' }}>
                          {relocPreview.missing_samples.map((p: string) => (
                            <div key={p} style={{ overflowWrap: 'anywhere' }}>{p}</div>
                          ))}
                        </div>
                      </div>
                    )}

                    {Array.isArray(relocPreview.new_samples) && relocPreview.new_samples.length > 0 && (
                      <div>
                        <div style={{ fontSize: 12, fontWeight: 600, color: '#7dd3fc', marginBottom: 4 }}>
                          Newly discovered under new root ({relocPreview.new_samples.length} shown)
                        </div>
                        <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-secondary)', maxHeight: 110, overflowY: 'auto', padding: '6px 8px', background: 'var(--bg-surface)', borderRadius: 'var(--radius-sm)' }}>
                          {relocPreview.new_samples.map((p: string) => (
                            <div key={p} style={{ overflowWrap: 'anywhere' }}>{p}</div>
                          ))}
                        </div>
                      </div>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        )}
      </Modal>

      {/* Delete Library Confirmation */}
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onClose={() => setDeleteTarget(null)}
        onConfirm={confirmDeleteLibrary}
        title="Remove Library Connection"
        busy={deleteBusy}
        confirmLabel="Remove Connection"
        danger
        message={
          <>
            Remove the connection <strong>&ldquo;{deleteTarget?.name}&rdquo;</strong> and its indexed catalog records from Depot?
            <br />
            <br />
            <strong>Your source files on disk ({deleteTarget?.root_path}) will NOT be modified or deleted.</strong>
          </>
        }
      />
    </div>
  );
};
