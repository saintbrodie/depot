import React, { useEffect, useRef, useState } from 'react';
import {
  CheckCircle2,
  Eye,
  EyeOff,
  FolderHeart,
  Globe,
  HardDrive,
  Keyboard,
  KeyRound,
  LayoutGrid,
  Loader2,
  Lock,
  LogOut,
  Search,
  Shield,
  ShieldOff,
  User as UserIcon,
  X,
  XCircle,
} from 'lucide-react';
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom';
import { api, formatJobType } from '../api';
import { useAuth } from '../AuthContext';
import { BackgroundJob } from '../types';
import { DepotLogo } from './DepotLogo';
import {
  formatCompletedResultSummary,
  formatJobHeadlineMetric,
  getJobElapsedSeconds,
  useLiveTick,
} from './JobProgress';
import { Modal } from './Modal';
import { claimPlayback } from '../mediaPlayback';

interface Props {
  searchQuery: string;
  onSearchChange: (q: string) => void;
  children: React.ReactNode;
}

export const Layout: React.FC<Props> = ({ searchQuery, onSearchChange, children }) => {
  useEffect(() => {
    const onPlay = (event: Event) => {
      if (event.target instanceof HTMLMediaElement) claimPlayback(event.target);
    };
    document.addEventListener('play', onPlay, true);
    return () => document.removeEventListener('play', onPlay, true);
  }, []);
  const { user, authRequired, noLoginRole, isAuthenticatedSession, isGuest, openAdminLogin, logout, refreshUser, notify } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const searchRef = useRef<HTMLInputElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [tokenModalOpen, setTokenModalOpen] = useState(false);
  const [pwModalOpen, setPwModalOpen] = useState(false);
  const [curPw, setCurPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [confirmPw, setConfirmPw] = useState('');
  const [showPw, setShowPw] = useState(false);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwError, setPwError] = useState('');
  const [tokens, setTokens] = useState<any[]>([]);
  const [newTokenName, setNewTokenName] = useState('');
  const [createdRawToken, setCreatedRawToken] = useState<string | null>(null);
  const [activeJobList, setActiveJobList] = useState<BackgroundJob[]>([]);
  const [recentFinished, setRecentFinished] = useState<BackgroundJob | null>(null);
  const [dismissedJobIds, setDismissedJobIds] = useState<Set<string>>(new Set());
  const seenFinishedIdsRef = useRef<Set<string>>(new Set());
  const seenFirstBatchIdsRef = useRef<Set<string>>(new Set());
  const [lanExposed, setLanExposed] = useState(false);
  const activeJobs = activeJobList.length;
  useLiveTick(activeJobs > 0);

  useEffect(() => {
    if (user?.role !== 'admin') {
      setLanExposed(false);
      return;
    }
    let alive = true;
    const checkLan = () => {
      api<{ is_exposed_now: boolean }>('/api/admin/network')
        .then((res) => {
          if (alive) setLanExposed(Boolean(res.is_exposed_now));
        })
        .catch(() => {});
    };
    checkLan();
    window.addEventListener('depot:network-changed', checkLan);
    return () => {
      alive = false;
      window.removeEventListener('depot:network-changed', checkLan);
    };
  }, [user?.role]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = document.activeElement?.tagName;
      const inField = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
      if (e.key === '/' && !inField) {
        e.preventDefault();
        searchRef.current?.focus();
      } else if (e.key === '?' && !inField && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        setShortcutsOpen(true);
      } else if (e.key === 'Escape' && menuOpen) {
        setMenuOpen(false);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [menuOpen]);

  useEffect(() => {
    if (!menuOpen) return;
    const onClickOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onClickOutside);
    return () => document.removeEventListener('mousedown', onClickOutside);
  }, [menuOpen]);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const poll = async () => {
      try {
        const res = await api<{ active: BackgroundJob[]; recently_finished: BackgroundJob[] }>('/api/jobs/active');
        if (!alive) return;
        const activeList = res.active || [];
        const finishedList = res.recently_finished || [];
        setActiveJobList(activeList);
        // Trigger a catalog refresh once on first committed scan batch and once at terminal status
        for (const job of activeList) {
          const addedOrUpdated = (job.progress_details?.added || 0) + (job.progress_details?.updated || 0);
          if (job.job_type === 'scan_library' && addedOrUpdated > 0 && !seenFirstBatchIdsRef.current.has(job.id)) {
            seenFirstBatchIdsRef.current.add(job.id);
            window.dispatchEvent(new CustomEvent('depot:catalog-updated', { detail: job }));
          }
        }
        for (const job of finishedList) {
          if (!seenFinishedIdsRef.current.has(job.id)) {
            seenFinishedIdsRef.current.add(job.id);
            window.dispatchEvent(new CustomEvent('depot:catalog-updated', { detail: job }));
          }
        }
        const latestDone = finishedList.find((j) => !dismissedJobIds.has(j.id)) || null;
        setRecentFinished(latestDone);
        const nextMs = activeList.length > 0 ? 1200 : 5000;
        timer = setTimeout(poll, nextMs);
      } catch {
        if (!alive) return;
        timer = setTimeout(poll, 5000);
      }
    };

    const triggerImmediate = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(poll, 120);
    };

    poll();
    window.addEventListener('depot:jobs-changed', triggerImmediate);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      window.removeEventListener('depot:jobs-changed', triggerImmediate);
    };
  }, [dismissedJobIds]);

  const formatJobTitle = (j: BackgroundJob) => {
    const label = formatJobType(j.job_type);
    return j.library_name ? `${label} — ${j.library_name}` : label;
  };

  const cancelJob = async (jobId: string) => {
    try {
      await api(`/api/admin/jobs/${jobId}/cancel`, { method: 'POST' });
      notify('Cancellation requested', 'info');
      window.dispatchEvent(new Event('depot:jobs-changed'));
    } catch (err: any) {
      notify(err.message || 'Could not cancel job', 'error');
    }
  };

  const openTokens = async () => {
    setMenuOpen(false);
    setCreatedRawToken(null);
    setTokenModalOpen(true);
    try {
      const res = await api<{ items: any[] }>('/api/auth/tokens');
      setTokens(res.items);
    } catch (err: any) {
      notify(err.message || 'Failed to load API tokens', 'error');
    }
  };

  const handleCreateToken = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTokenName.trim()) return;
    try {
      const res = await api('/api/auth/tokens', {
        method: 'POST',
        body: JSON.stringify({ name: newTokenName.trim(), scopes: ['read', 'download'] }),
      });
      setCreatedRawToken(res.token);
      setNewTokenName('');
      const list = await api<{ items: any[] }>('/api/auth/tokens');
      setTokens(list.items);
      notify('API token generated — copy it now', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed to create token', 'error');
    }
  };

  const handleRevokeToken = async (id: string) => {
    try {
      await api(`/api/auth/tokens/${id}`, { method: 'DELETE' });
      setTokens((prev) => prev.filter((t) => t.id !== id));
      notify('Token revoked', 'info');
    } catch (err: any) {
      notify(err.message || 'Failed to revoke token', 'error');
    }
  };

  const openChangePassword = () => {
    setMenuOpen(false);
    setCurPw('');
    setNewPw('');
    setConfirmPw('');
    setShowPw(false);
    setPwError('');
    setPwModalOpen(true);
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwError('');
    if (newPw.length < 8) {
      setPwError('New password must be at least 8 characters.');
      return;
    }
    if (newPw !== confirmPw) {
      setPwError('New passwords do not match.');
      return;
    }
    setPwBusy(true);
    try {
      await api('/api/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({ current_password: curPw, new_password: newPw }),
      });
      setPwModalOpen(false);
      await refreshUser();
      notify('Password updated successfully', 'success');
    } catch (err: any) {
      setPwError(err.message || 'Failed to update password');
    } finally {
      setPwBusy(false);
    }
  };

  // Deduplicate scan indicator: Storage page already shows inline per-library progress panels
  const showGlobalJobBanner = location.pathname !== '/libraries';

  return (
    <div className="app-shell">
      <header className="topbar">
        <Link to="/" className="brand">
          <DepotLogo size={32} />
        </Link>

        <nav className="topbar-nav" aria-label="Primary">
          <NavLink to="/" end className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
            <LayoutGrid size={15} /> Library
          </NavLink>
          <NavLink to="/collections" className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
            <FolderHeart size={15} /> Collections
          </NavLink>
          {user?.role === 'admin' && (
            <>
              <NavLink to="/libraries" className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
                <HardDrive size={15} /> Storage
              </NavLink>
              <NavLink to="/admin" className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}>
                <Shield size={15} /> Admin
                {activeJobs > 0 && <span className="badge badge-accent">{activeJobs}</span>}
              </NavLink>
            </>
          )}
        </nav>

        <form
          className="topbar-search"
          onSubmit={(e) => {
            e.preventDefault();
            const q = searchQuery.trim();
            const next = location.pathname === '/' ? new URLSearchParams(location.search) : new URLSearchParams();
            if (q) next.set('q', q);
            else next.delete('q');
            next.delete('page');
            const qs = next.toString();
            navigate(qs ? `/?${qs}` : '/');
          }}
        >
          <Search size={15} className="search-icon" aria-hidden="true" />
          <input
            ref={searchRef}
            type="text"
            aria-label="Search assets"
            placeholder="Search assets, tags, publishers, UE versions..."
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
          />
          {searchQuery ? (
            <button
              type="button"
              className="search-clear-btn"
              onClick={() => {
                onSearchChange('');
                searchRef.current?.focus();
              }}
              aria-label="Clear search"
            >
              <X size={14} />
            </button>
          ) : (
            <span className="search-kbd" aria-hidden="true">/</span>
          )}
        </form>

        <div className="topbar-right">
          {!isGuest && user?.role === 'admin' && lanExposed && (
            <Link
              to="/admin?tab=network"
              className="badge badge-cyan"
              title="Depot is exposed on your local network (0.0.0.0) — click to manage"
              style={{ padding: '4px 9px', cursor: 'pointer' }}
            >
              <Globe size={12} /> LAN
            </Link>
          )}
          {!isGuest && !authRequired && noLoginRole === 'admin' && (
            <Link
              to="/admin?tab=users"
              className="badge badge-accent"
              title="Legacy Open Admin is active. Anyone who can reach Depot has administrator access."
              style={{ padding: '4px 9px', cursor: 'pointer' }}
            >
              <ShieldOff size={12} /> Legacy Open Admin
            </Link>
          )}
          {user?.role === 'admin' && !authRequired && noLoginRole === 'user' && isAuthenticatedSession && (
            <Link
              to="/admin?tab=users"
              className="badge badge-success"
              title="Admin is unlocked in this browser"
              style={{ padding: '4px 9px', cursor: 'pointer' }}
            >
              <Shield size={12} /> Unlocked
            </Link>
          )}
          {isGuest ? (
            <button type="button" className="btn btn-sm" onClick={openAdminLogin}>
              <Lock size={14} /> Admin Sign-In
            </button>
          ) : (
            <div style={{ position: 'relative' }} ref={menuRef}>
              <button
                type="button"
                className="btn btn-sm"
                aria-expanded={menuOpen}
                aria-haspopup="menu"
                onClick={() => setMenuOpen((o) => !o)}
              >
                <UserIcon size={14} /> {user?.display_name || user?.username}
              </button>
              {menuOpen && (
                <div className="dropdown-menu" role="menu" style={{ minWidth: 215 }}>
                  <div style={{ padding: '6px 10px', borderBottom: '1px solid var(--border-subtle)', marginBottom: 4 }}>
                    <div style={{ fontWeight: 600, fontSize: 13 }}>{user?.display_name}</div>
                    <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                      {user?.username} · {user?.role}
                    </div>
                  </div>
                  <button type="button" className="dropdown-item" role="menuitem" onClick={openChangePassword}>
                    <Lock size={14} /> Change Password
                  </button>
                  <button type="button" className="dropdown-item" role="menuitem" onClick={openTokens}>
                    <KeyRound size={14} /> API / MCP Tokens
                  </button>
                  <Link to="/help/formats" className="dropdown-item" role="menuitem" onClick={() => setMenuOpen(false)}>
                    Supported formats
                  </Link>
                  <button
                    type="button"
                    className="dropdown-item"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      setShortcutsOpen(true);
                    }}
                  >
                    <Keyboard size={14} /> Keyboard Shortcuts
                  </button>
                  {(authRequired || isAuthenticatedSession) && (
                    <>
                      <div className="dropdown-divider" />
                      <button
                        type="button"
                        className="dropdown-item danger"
                        role="menuitem"
                        onClick={() => {
                          setMenuOpen(false);
                          logout();
                        }}
                      >
                        <LogOut size={14} /> {!authRequired ? 'Lock Admin (Sign Out)' : 'Sign out'}
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </header>

      {!isGuest && user?.must_change_password && (authRequired || isAuthenticatedSession) && (
        <div
          style={{
            background: 'rgba(245, 158, 11, 0.12)',
            borderBottom: '1px solid rgba(245, 158, 11, 0.3)',
            padding: '7px 20px',
            fontSize: 12.5,
            color: '#fcd34d',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 12,
            flexWrap: 'wrap',
          }}
        >
          <span>You are using the default administrator password. Update it before exposing Depot to your team.</span>
          <button type="button" className="btn btn-sm btn-primary" onClick={openChangePassword}>
            Change Password
          </button>
        </div>
      )}

      {showGlobalJobBanner && activeJobList.length > 0 ? (
        <div className="job-banner" role="status" aria-live="polite">
          {activeJobList.slice(0, 2).map((job) => {
            const indeterminate = !job.progress_total || job.progress_total <= 0;
            const pct = job.percent ?? (indeterminate ? 0 : Math.min(100, Math.round((job.progress_current / job.progress_total) * 100)));
            const currentPath = job.progress_details?.current_path;
            return (
              <div key={job.id} style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                <div className="job-banner-row">
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, flex: '1 1 300px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 9, fontSize: 13, flexWrap: 'wrap' }}>
                      <Loader2 size={15} className="spin" color="#fbbf24" style={{ flexShrink: 0 }} />
                      <strong>{formatJobTitle(job)}</strong>
                      <span style={{ color: 'var(--text-secondary)' }}>{job.stage}</span>
                    </div>
                    {currentPath && (
                      <div
                        className="mono"
                        title={currentPath}
                        style={{
                          fontSize: 11.5,
                          color: 'var(--text-muted)',
                          paddingLeft: 24,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        ↳ {currentPath}
                      </div>
                    )}
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <span className="mono" style={{ fontSize: 12, color: 'var(--accent-hover)' }}>
                      {formatJobHeadlineMetric(job, getJobElapsedSeconds(job))}
                    </span>
                    {user?.role === 'admin' && (
                      <>
                        <Link to="/admin?tab=jobs" className="btn btn-sm btn-ghost">
                          Jobs
                        </Link>
                        <button type="button" className="btn btn-sm btn-danger" onClick={() => cancelJob(job.id)}>
                          Cancel
                        </button>
                      </>
                    )}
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
          {activeJobList.length > 2 && (
            <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
              +{activeJobList.length - 2} more queued job(s)
            </div>
          )}
        </div>
      ) : showGlobalJobBanner && recentFinished ? (
        <div className={`job-banner ${recentFinished.status === 'failed' ? 'failed' : 'completed'}`} role="status">
          <div className="job-banner-row">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
              {recentFinished.status === 'failed' ? (
                <XCircle size={15} color="#fda4af" />
              ) : (
                <CheckCircle2 size={15} color="#6ee7b7" />
              )}
              <strong>{formatJobTitle(recentFinished)}</strong>
              <span style={{ color: 'var(--text-secondary)' }}>
                {recentFinished.error_message ||
                  formatCompletedResultSummary(recentFinished) ||
                  recentFinished.stage ||
                  recentFinished.status}
              </span>
            </div>
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => setDismissedJobIds((prev) => new Set(prev).add(recentFinished.id))}
            >
              Dismiss
            </button>
          </div>
          <div className="progress-track">
            <div
              className={`progress-fill ${recentFinished.status === 'failed' ? 'failed' : 'complete'}`}
              style={{ width: '100%' }}
            />
          </div>
        </div>
      ) : null}

      {children}

      <Modal
        open={shortcutsOpen}
        onClose={() => setShortcutsOpen(false)}
        title="Keyboard Shortcuts"
        maxWidth={400}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {[
            ['/', 'Focus search bar'],
            ['?', 'Open this shortcuts legend'],
            ['Esc', 'Close open dialog or menu'],
            ['← / →', 'Previous / next preview in Asset Detail'],
            ['Shift + Click', 'Select range of cards in Library'],
          ].map(([key, desc]) => (
            <div
              key={key}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
                padding: '6px 0',
                borderBottom: '1px solid var(--border-subtle)',
              }}
            >
              <span style={{ color: 'var(--text-secondary)', fontSize: 13 }}>{desc}</span>
              <kbd
                className="mono"
                style={{
                  fontSize: 11.5,
                  padding: '2px 7px',
                  borderRadius: 4,
                  background: 'var(--bg-input)',
                  border: '1px solid var(--border-default)',
                  color: 'var(--text-primary)',
                }}
              >
                {key}
              </kbd>
            </div>
          ))}
        </div>
      </Modal>

      <Modal
        open={pwModalOpen}
        onClose={() => setPwModalOpen(false)}
        title="Change Password"
        maxWidth={420}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setPwModalOpen(false)}>Cancel</button>
            <button type="submit" form="depot-change-pw-form" className="btn btn-primary" disabled={pwBusy}>
              {pwBusy ? 'Updating…' : 'Update Password'}
            </button>
          </>
        }
      >
        <form id="depot-change-pw-form" onSubmit={handleChangePassword} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="field">
            <label htmlFor="cpw-current">Current Password</label>
            <input
              id="cpw-current"
              type={showPw ? 'text' : 'password'}
              className="input"
              autoComplete="current-password"
              value={curPw}
              onChange={(e) => setCurPw(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="cpw-new">New Password (8+ characters)</label>
            <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
              <input
                id="cpw-new"
                type={showPw ? 'text' : 'password'}
                className="input"
                style={{ width: '100%', paddingRight: 40 }}
                autoComplete="new-password"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                required
                minLength={8}
              />
              <button
                type="button"
                className="search-clear-btn"
                style={{ right: 6 }}
                onClick={() => setShowPw((s) => !s)}
                aria-label={showPw ? 'Hide passwords' : 'Show passwords'}
              >
                {showPw ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            </div>
          </div>
          <div className="field">
            <label htmlFor="cpw-confirm">Confirm New Password</label>
            <input
              id="cpw-confirm"
              type={showPw ? 'text' : 'password'}
              className="input"
              autoComplete="new-password"
              value={confirmPw}
              onChange={(e) => setConfirmPw(e.target.value)}
              required
              minLength={8}
            />
          </div>
          {pwError && (
            <div
              style={{
                background: 'var(--rose-soft)',
                border: '1px solid rgba(244,63,94,0.35)',
                color: '#fda4af',
                padding: '8px 11px',
                borderRadius: 'var(--radius-sm)',
                fontSize: 12.5,
              }}
            >
              {pwError}
            </div>
          )}
        </form>
      </Modal>

      <Modal
        open={tokenModalOpen}
        onClose={() => setTokenModalOpen(false)}
        title="API & MCP Access Tokens"
      >
        <p style={{ color: 'var(--text-secondary)', marginTop: 0, fontSize: 13 }}>
          Use Bearer tokens for automated clients and the optional MCP server. Tokens inherit your role and library access permissions.
        </p>
        <div
          style={{
            fontSize: 12,
            color: 'var(--text-muted)',
            background: 'var(--bg-input)',
            border: '1px solid var(--border-subtle)',
            borderRadius: 'var(--radius-sm)',
            padding: '8px 10px',
            marginBottom: 14,
          }}
        >
          <strong>Scopes:</strong> <code className="mono">read</code> allows browsing, search, and metadata lookup;{' '}
          <code className="mono">download</code> allows streaming files and archives from connected libraries.
        </div>

        <form onSubmit={handleCreateToken} style={{ display: 'flex', gap: 8, marginBottom: 16 }}>
          <input
            className="input"
            style={{ flex: 1 }}
            aria-label="New token name"
            placeholder="Token name (e.g. MCP Agent)"
            value={newTokenName}
            onChange={(e) => setNewTokenName(e.target.value)}
          />
          <button type="submit" className="btn btn-primary">Generate Token</button>
        </form>

        {createdRawToken && (
          <div className="path-box" style={{ marginBottom: 16, borderColor: 'var(--accent)' }}>
            <span>{createdRawToken}</span>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                navigator.clipboard.writeText(createdRawToken);
                notify('Copied token to clipboard', 'success');
              }}
            >
              Copy
            </button>
          </div>
        )}

        <div className="data-table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Prefix</th>
                <th>Scopes</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {tokens.length === 0 && (
                <tr>
                  <td colSpan={4} style={{ textAlign: 'center', color: 'var(--text-muted)' }}>
                    No API tokens created yet.
                  </td>
                </tr>
              )}
              {tokens.map((t) => (
                <tr key={t.id}>
                  <td>{t.name}</td>
                  <td className="mono">{t.token_prefix}…</td>
                  <td>{t.scopes.join(', ')}</td>
                  <td style={{ textAlign: 'right' }}>
                    <button type="button" className="btn btn-sm btn-danger" onClick={() => handleRevokeToken(t.id)}>
                      Revoke
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Modal>
    </div>
  );
};
