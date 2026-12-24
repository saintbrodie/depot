import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Copy,
  Download,
  Edit3,
  Globe,
  Merge,
  Plus,
  RefreshCw,
  Terminal,
  Trash2,
  UserPlus,
} from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, formatBytes, formatFormatLabel, formatJobType, formatRelativeTime } from '../api';
import { useAuth } from '../AuthContext';
import { ConfirmDialog, PasswordResetModal, RenameModal } from '../components/Modal';
import { PhotoReviewQueue } from '../components/PhotoReviewQueue';
import { AiHostsPanel } from '../components/AiHostsPanel';
import {
  ActiveJobDetailCard,
  formatCompletedResultSummary,
  formatElapsed,
  formatJobHeadlineMetric,
  getJobElapsedSeconds,
  useLiveTick,
} from '../components/JobProgress';
import { BackgroundJob, CatalogHealth, CategorySummary, TagSummary, User } from '../types';

type AdminTab = 'overview' | 'jobs' | 'issues' | 'taxonomy' | 'users' | 'network' | 'ai' | 'settings' | 'audit' | 'photos';
type TaxonomySubTab = 'publishers' | 'tags' | 'categories';

const VALID_ADMIN_TABS: AdminTab[] = ['overview', 'jobs', 'issues', 'taxonomy', 'users', 'network', 'ai', 'settings', 'audit', 'photos'];
const PORT_PRESETS = [8000, 8080, 8888, 3000];

export const AdminDashboardPage: React.FC = () => {
  const { user, authRequired, noLoginRole, allowSelfRegistration, refreshAuthConfig, refreshUser, notify } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const [tab, setTab] = useState<AdminTab>(() => {
    const t = searchParams.get('tab') as AdminTab | null;
    return t && VALID_ADMIN_TABS.includes(t) ? t : 'overview';
  });

  useEffect(() => {
    const t = searchParams.get('tab') as AdminTab | null;
    if (t && VALID_ADMIN_TABS.includes(t) && t !== tab) {
      setTab(t);
    }
  }, [searchParams, tab]);

  const selectTab = (next: AdminTab) => {
    setTab(next);
    const params = new URLSearchParams(searchParams);
    if (next === 'overview') params.delete('tab');
    else params.set('tab', next);
    setSearchParams(params, { replace: true });
  };
  const [dash, setDash] = useState<any | null>(null);
  const [showEmptyCats, setShowEmptyCats] = useState(false);
  const [jobs, setJobs] = useState<BackgroundJob[]>([]);
  const [issues, setIssues] = useState<any | null>(null);
  const [catalogHealth, setCatalogHealth] = useState<CatalogHealth | null>(null);
  const [relReviews, setRelReviews] = useState<any[]>([]);
  const [aiSuggestions, setAiSuggestions] = useState<any[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [settings, setSettings] = useState<any[]>([]);
  const [settingDrafts, setSettingDrafts] = useState<Record<string, any>>({});
  const [audit, setAudit] = useState<any[]>([]);

  const [newUser, setNewUser] = useState({ username: '', email: '', display_name: '', password: '', role: 'user' });
  const [network, setNetwork] = useState<{
    expose_to_lan: boolean;
    configured_port: number;
    effective_host: string;
    effective_port: number;
    is_exposed_now: boolean;
    restart_required: boolean;
    can_auto_restart: boolean;
    hostname: string;
    primary_lan_ip: string | null;
    lan_urls: { label: string; url: string }[];
    firewall_command: string;
  } | null>(null);
  const [portInput, setPortInput] = useState('8000');
  const [networkBusy, setNetworkBusy] = useState(false);
  const [networkReconnecting, setNetworkReconnecting] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  // Taxonomy & cleanup state
  const [taxSub, setTaxSub] = useState<TaxonomySubTab>('publishers');
  const [pubSearch, setPubSearch] = useState('');
  const [publishers, setPublishers] = useState<{ name: string; asset_count: number }[]>([]);
  const [pubSuggestions, setPubSuggestions] = useState<
    { key: string; suggested_target: string; variants: { name: string; asset_count: number }[]; total_assets: number }[]
  >([]);
  const [selectedPubs, setSelectedPubs] = useState<Set<string>>(new Set());
  const [mergePubTarget, setMergePubTarget] = useState('');

  const [tagSearch, setTagSearch] = useState('');
  const [tags, setTags] = useState<TagSummary[]>([]);
  const [selectedTags, setSelectedTags] = useState<Set<string>>(new Set());
  const [mergeTagTarget, setMergeTagTarget] = useState('');

  const [categories, setCategories] = useState<CategorySummary[]>([]);
  const [newCat, setNewCat] = useState({ name: '', color: '#38bdf8', description: '' });

  // Modals & confirmations (replaces all window.prompt and unguarded destructive actions)
  const [pwResetTarget, setPwResetTarget] = useState<User | null>(null);
  const [renamePubTarget, setRenamePubTarget] = useState<string | null>(null);
  const [renameTagTarget, setRenameTagTarget] = useState<TagSummary | null>(null);
  const [editLinkTarget, setEditLinkTarget] = useState<{ link_id: string; url: string; asset_title: string } | null>(null);
  const [confirmState, setConfirmState] = useState<{
    title: string;
    message: React.ReactNode;
    confirmLabel: string;
    danger?: boolean;
    onConfirm: () => Promise<void>;
  } | null>(null);

  const loadDashboard = useCallback(async () => {
    try {
      const d = await api('/api/admin/dashboard');
      setDash(d);
    } catch (err: any) {
      notify(err.message || 'Failed loading dashboard', 'error');
    }
  }, [notify]);

  const loadJobs = useCallback(async () => {
    try {
      const j = await api<{ items: BackgroundJob[] }>('/api/admin/jobs?limit=40');
      setJobs(j.items);
    } catch {
      // background poll
    }
  }, []);

  const loadIssues = useCallback(async () => {
    try {
      const [res, health, rels, aiSug] = await Promise.all([
        api('/api/admin/issues'),
        api<CatalogHealth>('/api/health/catalog'),
        api<{ items: any[] }>('/api/admin/relationships/review').catch(() => ({ items: [] })),
        api<{ items: any[] }>('/api/ai/suggestions?decision=pending').catch(() => ({ items: [] })),
      ]);
      setIssues(res);
      setCatalogHealth(health);
      setRelReviews(rels.items || []);
      setAiSuggestions(aiSug.items || []);
    } catch (err: any) {
      notify(err.message || 'Failed loading issues', 'error');
    }
  }, [notify]);

  const loadSettings = useCallback(async () => {
    try {
      const r = await api<{ items: any[] }>('/api/admin/settings');
      setSettings(r.items);
      const drafts: Record<string, any> = {};
      for (const s of r.items) drafts[s.key] = s.value;
      setSettingDrafts(drafts);
    } catch (err: any) {
      notify(err.message || 'Failed loading settings', 'error');
    }
  }, [notify]);

  const hasActiveJobs = jobs.some((j) => j.status === 'running' || j.status === 'queued');
  useLiveTick(tab === 'jobs' && hasActiveJobs);

  useEffect(() => {
    loadDashboard();
    loadJobs();
  }, [loadDashboard, loadJobs]);

  useEffect(() => {
    const intervalMs = hasActiveJobs ? 1500 : 4000;
    const timer = setInterval(loadJobs, intervalMs);
    return () => clearInterval(timer);
  }, [loadJobs, hasActiveJobs]);

  const loadPublishers = useCallback(async () => {
    const qs = pubSearch.trim() ? `?q=${encodeURIComponent(pubSearch.trim())}` : '';
    const res = await api<{ items: { name: string; asset_count: number }[]; suggestions: any[] }>(
      `/api/admin/publishers${qs}`
    );
    setPublishers(res.items);
    setPubSuggestions(res.suggestions || []);
  }, [pubSearch]);

  const loadTags = useCallback(async () => {
    const res = await api<{ items: TagSummary[] }>('/api/tags');
    setTags(res.items);
  }, []);

  const loadCategories = useCallback(async () => {
    const res = await api<{ items: CategorySummary[] }>('/api/categories');
    setCategories(res.items);
  }, []);

  const loadNetwork = useCallback(async () => {
    const res = await api('/api/admin/network');
    setNetwork(res);
    setPortInput(String(res.configured_port ?? res.effective_port ?? 8000));
    return res;
  }, []);

  const copyText = async (key: string, text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      notify(`Copied ${label}`, 'success');
      setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1800);
    } catch {
      notify('Could not copy to clipboard', 'error');
    }
  };

  const toggleExposeLan = async () => {
    if (!network || networkBusy || networkReconnecting) return;
    const nextValue = !network.expose_to_lan;
    setNetworkBusy(true);
    try {
      const res = await api('/api/admin/network', {
        method: 'PATCH',
        body: JSON.stringify({ expose_to_lan: nextValue, auto_restart: true }),
      });
      setNetwork(res);
      if (res.restarting) {
        setNetworkReconnecting(true);
        notify(
          nextValue
            ? 'Exposing Depot to LAN — rebinding server (2–3s)…'
            : 'Switching to localhost only — rebinding server (2–3s)…',
          'info'
        );
        const deadline = Date.now() + 18000;
        let reconnected = false;
        await new Promise((r) => setTimeout(r, 900));
        while (Date.now() < deadline) {
          try {
            const latest = await api('/api/admin/network');
            setNetwork(latest);
            window.dispatchEvent(new Event('depot:network-changed'));
            reconnected = true;
            notify(
              latest.is_exposed_now
                ? `Depot is now exposed on LAN (${latest.effective_host}:${latest.effective_port})`
                : `Depot is now restricted to localhost (${latest.effective_host}:${latest.effective_port})`,
              'success'
            );
            break;
          } catch {
            await new Promise((r) => setTimeout(r, 500));
          }
        }
        setNetworkReconnecting(false);
        if (!reconnected) {
          notify('Server is taking longer than expected to restart — refresh this page in a moment.', 'error');
        }
      } else {
        window.dispatchEvent(new Event('depot:network-changed'));
        if (res.restart_required) {
          notify('LAN setting saved — restart Depot using start-prod.ps1 or run_server.py to apply bind change.', 'info');
        } else {
          notify(nextValue ? 'LAN access enabled' : 'Restricted to localhost only', 'success');
        }
      }
    } catch (err: any) {
      notify(err.message || 'Failed updating network settings', 'error');
    } finally {
      setNetworkBusy(false);
    }
  };

  const applyPort = async () => {
    if (!network || networkBusy || networkReconnecting) return;
    const parsedPort = Number(portInput.trim());
    if (!Number.isInteger(parsedPort) || parsedPort < 1 || parsedPort > 65535) {
      notify('Port must be a whole number between 1 and 65535.', 'error');
      return;
    }
    setNetworkBusy(true);
    try {
      const res = await api('/api/admin/network', {
        method: 'PATCH',
        body: JSON.stringify({ port: parsedPort, auto_restart: true }),
      });
      setNetwork(res);
      setPortInput(String(res.configured_port));
      if (res.restarting && parsedPort !== network.effective_port) {
        setNetworkReconnecting(true);
        const newOrigin = `${window.location.protocol}//${window.location.hostname}:${parsedPort}`;
        const targetUrl = `${newOrigin}/admin?tab=network`;
        notify(`Switching Depot to port ${parsedPort} — redirecting automatically…`, 'info');
        const deadline = Date.now() + 18000;
        await new Promise((r) => setTimeout(r, 900));
        while (Date.now() < deadline) {
          try {
            const healthResp = await fetch(`${newOrigin}/api/health`, { mode: 'cors' });
            if (healthResp.ok) {
              window.location.assign(targetUrl);
              return;
            }
          } catch {
            // server still rebinding
          }
          await new Promise((r) => setTimeout(r, 500));
        }
        setNetworkReconnecting(false);
        notify(`Port changed to ${parsedPort}. Open ${targetUrl} if redirect did not complete.`, 'info');
      } else if (res.restart_required) {
        notify(`Port ${parsedPort} saved — restart Depot with run_server.py or scripts\\start-prod.ps1 to apply.`, 'info');
      } else {
        notify(`Depot is listening on port ${parsedPort}`, 'success');
      }
    } catch (err: any) {
      notify(err.message || 'Failed updating server port', 'error');
    } finally {
      setNetworkBusy(false);
    }
  };

  useEffect(() => {
    if (tab === 'issues' && !issues) loadIssues();
    if (tab === 'taxonomy') {
      if (taxSub === 'publishers') loadPublishers().catch((e: any) => notify(e.message, 'error'));
      if (taxSub === 'tags') loadTags().catch((e: any) => notify(e.message, 'error'));
      if (taxSub === 'categories') loadCategories().catch((e: any) => notify(e.message, 'error'));
    }
    if (tab === 'users') {
      api<{ items: User[] }>('/api/users').then((r) => setUsers(r.items)).catch((e: any) => notify(e.message, 'error'));
    }
    if (tab === 'network') {
      loadNetwork().catch((e: any) => notify(e.message || 'Failed loading network settings', 'error'));
    }
    if (tab === 'settings') loadSettings();
    if (tab === 'audit') api<{ items: any[] }>('/api/admin/audit-logs').then((r) => setAudit(r.items)).catch((e: any) => notify(e.message, 'error'));
  }, [tab, taxSub, issues, loadIssues, loadPublishers, loadTags, loadCategories, loadNetwork, loadSettings, notify]);

  const mergePublisherNames = async (sources: string[], target: string) => {
    const cleanTarget = target.trim();
    if (!sources.length || !cleanTarget) return;
    try {
      const res = await api<{ updated_assets: number; matched_assets: number; target_publisher: string }>(
        '/api/admin/publishers/merge',
        {
          method: 'POST',
          body: JSON.stringify({ source_publishers: sources, target_publisher: cleanTarget }),
        }
      );
      notify(
        `Combined into "${res.target_publisher}" (${res.matched_assets} assets protected from auto-overwrite)`,
        'success'
      );
      setSelectedPubs(new Set());
      setMergePubTarget('');
      loadPublishers();
      loadDashboard();
    } catch (err: any) {
      notify(err.message || 'Merge failed', 'error');
    }
  };

  const mergeTagIds = async (sourceIds: string[], targetName: string) => {
    const cleanTarget = targetName.trim();
    if (!sourceIds.length || !cleanTarget) return;
    try {
      const res = await api<{ affected_assets: number; removed_tags: number; target_tag: { name: string } }>(
        '/api/admin/tags/merge',
        {
          method: 'POST',
          body: JSON.stringify({ source_tag_ids: sourceIds, target_name: cleanTarget }),
        }
      );
      notify(
        `Merged into "#${res.target_tag.name}" (${res.affected_assets} assets updated, ${res.removed_tags} old tag(s) removed)`,
        'success'
      );
      setSelectedTags(new Set());
      setMergeTagTarget('');
      loadTags();
    } catch (err: any) {
      notify(err.message || 'Tag merge failed', 'error');
    }
  };

  const togglePubSelect = (name: string) => {
    setSelectedPubs((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      if (next.size > 0 && !mergePubTarget) {
        const picked = publishers.filter((p) => next.has(p.name)).sort((a, b) => b.asset_count - a.asset_count);
        if (picked[0]) setMergePubTarget(picked[0].name);
      }
      return next;
    });
  };

  const toggleTagSelect = (id: string) => {
    setSelectedTags((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      if (next.size > 0 && !mergeTagTarget) {
        const picked = tags
          .filter((t) => next.has(t.id))
          .sort((a, b) => (b.asset_count || 0) - (a.asset_count || 0));
        if (picked[0]) setMergeTagTarget(picked[0].name);
      }
      return next;
    });
  };

  const executeClearCache = async () => {
    try {
      const res = await api('/api/admin/cache/clear', { method: 'POST' });
      notify(`Cleared ${res.removed_files} cached archive(s) (${formatBytes(res.removed_bytes, true)})`, 'success');
      loadDashboard();
    } catch (err: any) {
      notify(err.message || 'Failed clearing archive cache', 'error');
    }
  };

  const createUser = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api('/api/users', { method: 'POST', body: JSON.stringify(newUser) });
      setNewUser({ username: '', email: '', display_name: '', password: '', role: 'user' });
      const r = await api<{ items: User[] }>('/api/users');
      setUsers(r.items);
      notify('User account created', 'success');
    } catch (err: any) {
      notify(err.message || 'Failed creating user', 'error');
    }
  };

  const saveTypedSetting = async (key: string, originalValue: any) => {
    const draft = settingDrafts[key];
    let payloadVal: any = draft;
    if (typeof originalValue === 'number') {
      const num = Number(draft);
      if (Number.isNaN(num) || !Number.isFinite(num)) {
        notify(`"${key}" must be a valid number`, 'error');
        return;
      }
      if (num < 0) {
        notify(`"${key}" cannot be negative`, 'error');
        return;
      }
      payloadVal = num;
    } else if (typeof originalValue === 'boolean') {
      payloadVal = Boolean(draft);
    }
    try {
      await api('/api/admin/settings', {
        method: 'PATCH',
        body: JSON.stringify({ updates: { [key]: payloadVal } }),
      });
      setSettings((prev) => prev.map((s) => (s.key === key ? { ...s, value: payloadVal } : s)));
      setSettingDrafts((prev) => ({ ...prev, [key]: payloadVal }));
      notify(`Updated ${key}`, 'success');
    } catch (err: any) {
      notify(err.message || `Failed updating ${key}`, 'error');
    }
  };

  const toggleBooleanSetting = async (key: string, nextVal: boolean) => {
    try {
      await api('/api/admin/settings', {
        method: 'PATCH',
        body: JSON.stringify({ updates: { [key]: nextVal } }),
      });
      setSettings((prev) => prev.map((s) => (s.key === key ? { ...s, value: nextVal } : s)));
      setSettingDrafts((prev) => ({ ...prev, [key]: nextVal }));
      notify(`${key} ${nextVal ? 'enabled' : 'disabled'}`, 'success');
    } catch (err: any) {
      notify(err.message || `Failed updating ${key}`, 'error');
    }
  };

  const toggleRequireLogin = async (nextRequired: boolean) => {
    try {
      await api('/api/auth/access-settings', {
        method: 'PATCH',
        body: JSON.stringify({ auth_required: nextRequired }),
      });
      await refreshAuthConfig();
      await refreshUser();
      notify(
        nextRequired ? 'Login is now required' : 'No-Login Mode enabled',
        nextRequired ? 'success' : 'info'
      );
    } catch (err: any) {
      notify(err.message || 'Failed updating access setting', 'error');
    }
  };

  const setNoLoginRoleSetting = async (nextRole: 'user' | 'admin') => {
    try {
      await api('/api/auth/access-settings', {
        method: 'PATCH',
        body: JSON.stringify({ no_login_role: nextRole }),
      });
      await refreshAuthConfig();
      await refreshUser();
      notify(
        nextRole === 'user'
          ? 'Visitors are now read-only; Admin stays unlocked in this browser session'
          : 'Open Admin enabled for solo/single-user No-Login Mode',
        nextRole === 'user' ? 'success' : 'info'
      );
    } catch (err: any) {
      notify(err.message || 'Failed updating visitor access level', 'error');
    }
  };

  const nonZeroCats = (dash?.categories || []).filter((c: any) => c.count > 0);
  const emptyCatCount = (dash?.categories || []).length - nonZeroCats.length;
  const displayedCats = showEmptyCats ? dash?.categories || [] : nonZeroCats;

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Administration</h1>
          <p className="page-subtitle">Catalog health, background indexing jobs, cache limits, and security audit logs.</p>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <a href="/api/admin/export?fmt=json" className="btn btn-sm">
            <Download size={13} /> Export JSON
          </a>
          <a href="/api/admin/export?fmt=csv" className="btn btn-sm">
            <Download size={13} /> Export CSV
          </a>
          <button type="button" className="btn btn-sm" onClick={() => { loadDashboard(); loadJobs(); }}>
            <RefreshCw size={13} /> Refresh
          </button>
        </div>
      </div>

      <div className="tabs" role="tablist">
        {([
          ['overview', 'Overview'],
          ['jobs', `Background Jobs (${jobs.filter((j) => j.status === 'running' || j.status === 'queued').length})`],
          ['issues', 'Issue Center'],
          ['photos', 'Photo Review'],
          ['taxonomy', 'Cleanup & Taxonomy'],
          ['users', 'Users & Roles'],
          ['network', 'Network & LAN'],
          ['ai', 'AI & Models'],
          ['settings', 'Cache & Settings'],
          ['audit', 'Audit Log'],
        ] as [AdminTab, string][]).map(([k, label]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={tab === k}
            className={`tab-btn ${tab === k ? 'active' : ''}`}
            onClick={() => selectTab(k)}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === 'photos' && <PhotoReviewQueue />}

      {tab === 'overview' && dash && (
        <div>
          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">Indexed Assets</div>
              <div className="kpi-value">{dash.totals.assets.toLocaleString()}</div>
              <div className="kpi-sub">{dash.totals.libraries_online}/{dash.totals.libraries} libraries online</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Indexed Storage</div>
              <div className="kpi-value">{formatBytes(dash.totals.storage_bytes)}</div>
              <div className="kpi-sub">{dash.totals.downloads_total} total downloads</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Preview Coverage</div>
              <div className="kpi-value">{dash.completeness.preview_pct}%</div>
              <div className="kpi-sub">{dash.totals.assets_without_previews} missing previews</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Archive Cache</div>
              <div className="kpi-value">{formatBytes(dash.archive_cache.used_bytes, true)}</div>
              <div className="kpi-sub" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                <span>{dash.archive_cache.used_percent}% of {formatBytes(dash.archive_cache.max_bytes)}</span>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  onClick={() =>
                    setConfirmState({
                      title: 'Clear Archive Cache',
                      message: `Delete all cached on-demand ZIP archives (${formatBytes(dash.archive_cache.used_bytes, true)})? Source assets in your library are untouched and archives will regenerate on demand.`,
                      confirmLabel: 'Clear Cache',
                      danger: true,
                      onConfirm: executeClearCache,
                    })
                  }
                >
                  <Trash2 size={12} /> Clear
                </button>
              </div>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 18 }}>
            <div className="panel">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, gap: 8 }}>
                <h2 style={{ margin: 0, fontSize: 15 }}>Category Breakdown</h2>
                {emptyCatCount > 0 && (
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => setShowEmptyCats((s) => !s)}
                  >
                    {showEmptyCats ? 'Hide empty' : `Show ${emptyCatCount} empty`}
                  </button>
                )}
              </div>
              {displayedCats.map((c: any) => {
                const max = Math.max(1, dash.categories[0]?.count || 1);
                return (
                  <div key={c.slug} className="bar-row">
                    <span>{c.name}</span>
                    <div className="progress-track">
                      <div className="progress-fill" style={{ width: `${(c.count / max) * 100}%`, background: c.color }} />
                    </div>
                    <span className="mono" style={{ textAlign: 'right' }}>{c.count}</span>
                  </div>
                );
              })}
            </div>

            <div className="panel">
              <h2 style={{ margin: '0 0 14px', fontSize: 15 }}>Metadata Completeness</h2>
              {[
                ['Store Links Present', dash.completeness.link_pct],
                ['Description Populated', dash.completeness.description_pct],
                ['Publisher Populated', dash.completeness.publisher_pct],
                ['Preview Image Cached', dash.completeness.preview_pct],
              ].map(([label, pct]) => (
                <div key={label as string} className="bar-row">
                  <span>{label}</span>
                  <div className="progress-track">
                    <div className="progress-fill" style={{ width: `${pct}%` }} />
                  </div>
                  <span className="mono" style={{ textAlign: 'right' }}>{pct}%</span>
                </div>
              ))}

              <h2 style={{ margin: '22px 0 10px', fontSize: 15 }}>Package Formats</h2>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {dash.formats.map((f: any) => (
                  <span key={f.format} className="badge badge-neutral">
                    {formatFormatLabel(f.format)}: <strong className="mono">{f.count}</strong>
                  </span>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}

      {tab === 'jobs' && (() => {
        const runningJobs = jobs.filter((j) => j.status === 'running');
        const cancelJobById = async (jobId: string) => {
          try {
            await api(`/api/admin/jobs/${jobId}/cancel`, { method: 'POST' });
            notify('Cancellation requested', 'info');
            loadJobs();
          } catch (err: any) {
            notify(err.message || 'Failed to cancel job', 'error');
          }
        };
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            {runningJobs.map((j) => (
              <ActiveJobDetailCard key={j.id} job={j} onCancel={cancelJobById} />
            ))}
            <div className="data-table-wrap">
              <table className="data-table">
                <thead>
                  <tr><th>Type</th><th>Status</th><th>Progress</th><th>Stage</th><th>Created</th><th></th></tr>
                </thead>
                <tbody>
                  {jobs.length === 0 && (
                    <tr><td colSpan={6} style={{ textAlign: 'center', color: 'var(--text-muted)' }}>No background jobs yet.</td></tr>
                  )}
                  {jobs.map((j) => {
                    const isRunning = j.status === 'running';
                    const elapsed = getJobElapsedSeconds(j);
                    const resultSummary = j.status === 'completed' ? formatCompletedResultSummary(j) : null;
                    return (
                      <tr key={j.id}>
                        <td style={{ fontWeight: 500 }}>
                          <div>{formatJobType(j.job_type)}</div>
                          {j.library_name && (
                            <div style={{ fontSize: 11.5, color: 'var(--text-muted)', fontWeight: 400 }}>{j.library_name}</div>
                          )}
                        </td>
                        <td>
                          <span className={`badge ${j.status === 'completed' ? 'badge-success' : j.status === 'failed' ? 'badge-danger' : 'badge-accent'}`}>
                            {j.status}
                          </span>
                        </td>
                        <td style={{ minWidth: 165 }}>
                          {j.progress_total > 0 ? (
                            <>
                              <div className="progress-track">
                                <div className="progress-fill" style={{ width: `${Math.min(100, (j.progress_current / j.progress_total) * 100)}%` }} />
                              </div>
                              <div className="mono" style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 3 }}>
                                {j.progress_current.toLocaleString()} / {j.progress_total.toLocaleString()}
                              </div>
                            </>
                          ) : isRunning ? (
                            <>
                              <div className="progress-track">
                                <div className="progress-fill indeterminate" />
                              </div>
                              <div className="mono" style={{ fontSize: 11, color: 'var(--accent-hover)', marginTop: 3 }}>
                                {formatJobHeadlineMetric(j, elapsed)}
                              </div>
                            </>
                          ) : '—'}
                        </td>
                        <td style={{ fontSize: 12.5 }}>
                          <div>{j.error_message || j.stage}</div>
                          {resultSummary && (
                            <div className="mono" style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>
                              {resultSummary}
                            </div>
                          )}
                        </td>
                        <td style={{ whiteSpace: 'nowrap', color: 'var(--text-secondary)' }}>
                          <div>{formatRelativeTime(j.created_at)}</div>
                          {elapsed !== null && (
                            <div className="mono" style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>
                              {formatElapsed(elapsed)}
                            </div>
                          )}
                        </td>
                        <td>
                          {(j.status === 'queued' || j.status === 'running') && (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              onClick={() => cancelJobById(j.id)}
                            >
                              Cancel
                            </button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        );
      })()}

      {tab === 'issues' && issues && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          {catalogHealth && (
            <div className="panel">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 8, flexWrap: 'wrap' }}>
                <h2 style={{ margin: 0, fontSize: 16 }}>Catalog Health &amp; Coverage</h2>
                <button type="button" className="btn btn-sm" onClick={loadIssues}>
                  <RefreshCw size={12} /> Refresh
                </button>
              </div>
              <div className="stat-grid" style={{ marginBottom: 14 }}>
                <div className="stat-card">
                  <div className="stat-label">Visible Assets</div>
                  <div className="stat-value mono">{catalogHealth.denominators.total_assets}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Libraries Online / Offline</div>
                  <div className="stat-value mono">
                    {catalogHealth.denominators.online_libraries} / {catalogHealth.denominators.offline_libraries}
                  </div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Uncategorized / Unknown</div>
                  <div className="stat-value mono">{catalogHealth.uncategorized.count}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Missing Previews</div>
                  <div className="stat-value mono">{catalogHealth.missing_previews.count}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Exact Duplicates</div>
                  <div className="stat-value mono">{catalogHealth.exact_duplicates.group_count}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Exclusion Rules</div>
                  <div className="stat-value mono">{catalogHealth.denominators.excluded_rules_count}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Failed Jobs</div>
                  <div className="stat-value mono">{catalogHealth.failed_jobs_count}</div>
                </div>
                {catalogHealth.pending_reviews && (
                  <div className="stat-card">
                    <div className="stat-label">Pending Reviews</div>
                    <div className="stat-value mono">
                      {catalogHealth.pending_reviews.photo_reviews +
                        catalogHealth.pending_reviews.relationship_reviews +
                        catalogHealth.pending_reviews.ai_suggestions}
                    </div>
                  </div>
                )}
              </div>

              {catalogHealth.uncategorized.items.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  <h3 style={{ margin: '0 0 6px', fontSize: 13.5, color: 'var(--text-secondary)' }}>
                    Uncategorized / Unknown ({catalogHealth.uncategorized.count})
                  </h3>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {catalogHealth.uncategorized.items.slice(0, 12).map((u) => (
                      <Link key={u.id} to={`/assets/${u.id}`} className="badge badge-neutral">
                        {u.title} ({u.package_format})
                      </Link>
                    ))}
                  </div>
                </div>
              )}

              {catalogHealth.exact_duplicates.groups.length > 0 && (
                <div style={{ marginTop: 12 }}>
                  <h3 style={{ margin: '0 0 6px', fontSize: 13.5, color: 'var(--text-secondary)' }}>
                    Byte-Verified Exact Duplicates ({catalogHealth.exact_duplicates.group_count})
                  </h3>
                  {catalogHealth.exact_duplicates.groups.map((g) => (
                    <div key={g.sha256} style={{ fontSize: 12, padding: '6px 0', borderBottom: '1px solid var(--border-subtle)' }}>
                      <span className="mono">{g.sha256.slice(0, 12)}…</span> · {formatBytes(g.byte_size)} ({g.count} occurrences)
                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 3 }}>
                        {g.assets.map((o) => (
                          <Link key={o.id} to={`/assets/${o.id}`} style={{ color: 'var(--cyan)' }}>
                            {o.library_name}: {o.relative_path}
                          </Link>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {relReviews.length > 0 && (
            <div className="panel">
              <h2 style={{ margin: '0 0 10px', fontSize: 16 }}>Pending Relationship Reviews ({relReviews.length})</h2>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {relReviews.map((r) => (
                  <div key={r.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', borderBottom: '1px solid var(--border-subtle)', paddingBottom: 8 }}>
                    <div style={{ fontSize: 12.5 }}>
                      <strong>{r.parent_filename}</strong> → <strong>{r.child_filename}</strong>{' '}
                      <span className="badge badge-neutral">{r.role}</span>
                      <div style={{ color: 'var(--text-muted)', fontSize: 11.5 }}>{r.evidence}</div>
                    </div>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={async () => {
                          await api(`/api/admin/relationships/review/${r.id}`, {
                            method: 'POST',
                            body: JSON.stringify({ decision: 'accepted' }),
                          });
                          notify('Relationship accepted', 'success');
                          loadIssues();
                        }}
                      >
                        Approve
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={async () => {
                          await api(`/api/admin/relationships/review/${r.id}`, {
                            method: 'POST',
                            body: JSON.stringify({ decision: 'rejected' }),
                          });
                          notify('Relationship rejected', 'info');
                          loadIssues();
                        }}
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {aiSuggestions.length > 0 && (
            <div className="panel">
              <h2 style={{ margin: '0 0 10px', fontSize: 16 }}>Pending AI Suggestions ({aiSuggestions.length})</h2>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {aiSuggestions.map((s) => (
                  <div key={s.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', borderBottom: '1px solid var(--border-subtle)', paddingBottom: 8 }}>
                    <div style={{ fontSize: 12.5 }}>
                      <Link to={`/assets/${s.asset_id}`} style={{ color: 'var(--cyan)' }}>{s.field_name}</Link>:{' '}
                      <span className="mono">{JSON.stringify(s.proposed_value)}</span>
                      <div style={{ color: 'var(--text-muted)', fontSize: 11.5 }}>{s.model} · {s.evidence}</div>
                    </div>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={async () => {
                          await api(`/api/ai/suggestions/${s.id}/review`, {
                            method: 'POST',
                            body: JSON.stringify({ decision: 'approved' }),
                          });
                          notify('AI suggestion approved', 'success');
                          loadIssues();
                        }}
                      >
                        Approve
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={async () => {
                          await api(`/api/ai/suggestions/${s.id}/review`, {
                            method: 'POST',
                            body: JSON.stringify({ decision: 'rejected' }),
                          });
                          notify('AI suggestion rejected', 'info');
                          loadIssues();
                        }}
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="panel">
            <h2 style={{ margin: '0 0 10px', fontSize: 16 }}>Broken / Blocked Marketplace Links ({issues.broken_links.length})</h2>
            {issues.broken_links.length === 0 ? (
              <div style={{ color: 'var(--text-muted)' }}>No broken or blocked links flagged.</div>
            ) : (
              <div className="data-table-wrap">
                <table className="data-table">
                  <thead><tr><th>Asset</th><th>Marketplace</th><th>Status</th><th>Detail</th><th style={{ textAlign: 'right' }}>Actions</th></tr></thead>
                  <tbody>
                    {issues.broken_links.map((b: any) => (
                      <tr key={b.link_id}>
                        <td><Link to={`/assets/${b.asset_id}`} style={{ color: 'var(--cyan)' }}>{b.asset_title}</Link></td>
                        <td>{b.marketplace}</td>
                        <td><span className="badge badge-danger">{b.status}</span></td>
                        <td style={{ fontSize: 12, color: 'var(--text-secondary)', maxWidth: 260, overflowWrap: 'anywhere' }}>{b.error || b.url}</td>
                        <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                          <button
                            type="button"
                            className="btn btn-sm"
                            style={{ marginRight: 6 }}
                            onClick={async () => {
                              try {
                                await api(`/api/admin/links/${b.link_id}/recheck`, { method: 'POST' });
                                notify(`Queued re-check for "${b.asset_title}"`, 'info');
                                window.dispatchEvent(new Event('depot:jobs-changed'));
                                loadIssues();
                              } catch (err: any) {
                                notify(err.message || 'Failed queuing re-check', 'error');
                              }
                            }}
                          >
                            <RefreshCw size={12} /> Re-check
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => setEditLinkTarget({ link_id: b.link_id, url: b.url, asset_title: b.asset_title })}
                          >
                            <Edit3 size={12} /> Edit URL
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="panel">
            <h2 style={{ margin: '0 0 10px', fontSize: 16 }}>Potential Duplicates ({issues.potential_duplicates.length})</h2>
            {issues.potential_duplicates.length === 0 ? (
              <div style={{ color: 'var(--text-muted)' }}>No duplicate slugs detected.</div>
            ) : (
              issues.potential_duplicates.map((d: any) => (
                <div key={d.slug} style={{ padding: '8px 0', borderBottom: '1px solid var(--border-subtle)' }}>
                  <strong>{d.slug}</strong> ({d.count})
                  <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                    {d.assets.map((a: any) => (
                      <div key={a.id} className="mono" style={{ overflowWrap: 'anywhere' }}>
                        <Link to={`/assets/${a.id}`} style={{ color: 'var(--text-secondary)' }}>{a.relative_path}</Link> ({formatBytes(a.size_bytes)})
                      </div>
                    ))}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {tab === 'taxonomy' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div className="shelf-tabs" style={{ marginBottom: 0 }}>
            {([
              ['publishers', 'Publishers'],
              ['tags', 'Tags'],
              ['categories', 'Categories'],
            ] as [TaxonomySubTab, string][]).map(([k, label]) => (
              <button
                key={k}
                type="button"
                className={`shelf-pill ${taxSub === k ? 'active' : ''}`}
                onClick={() => setTaxSub(k)}
              >
                {label}
              </button>
            ))}
          </div>

          {taxSub === 'publishers' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              {pubSuggestions.length > 0 && (
                <div className="panel" style={{ borderColor: 'rgba(245, 158, 11, 0.35)', background: 'rgba(245, 158, 11, 0.05)' }}>
                  <h2 style={{ margin: '0 0 10px', fontSize: 15 }}>
                    Suggested Publisher Merges ({pubSuggestions.length})
                  </h2>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    {pubSuggestions.map((sg) => (
                      <div
                        key={sg.key}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          gap: 12,
                          flexWrap: 'wrap',
                          padding: '10px 12px',
                          background: 'var(--bg-surface)',
                          border: '1px solid var(--border-subtle)',
                          borderRadius: 'var(--radius-sm)',
                        }}
                      >
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                          {sg.variants.map((v) => (
                            <span key={v.name} className="badge badge-neutral">
                              {v.name} <strong className="mono">{v.asset_count}</strong>
                            </span>
                          ))}
                          <span style={{ color: 'var(--text-muted)', fontSize: 12.5 }}>
                            → <strong>{sg.suggested_target}</strong> ({sg.total_assets} total)
                          </span>
                        </div>
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() =>
                            mergePublisherNames(
                              sg.variants.map((v) => v.name),
                              sg.suggested_target
                            )
                          }
                        >
                          <Merge size={13} /> Merge into &ldquo;{sg.suggested_target}&rdquo;
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
                  <input
                    className="input"
                    aria-label="Filter publishers"
                    style={{ flex: 1, minWidth: 200 }}
                    placeholder="Filter publishers (e.g. Vigilante)…"
                    value={pubSearch}
                    onChange={(e) => setPubSearch(e.target.value)}
                  />
                  {selectedPubs.size > 0 && (
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      <span className="badge badge-accent">{selectedPubs.size} selected</span>
                      <input
                        className="input"
                        aria-label="Canonical publisher name"
                        style={{ width: 200 }}
                        placeholder="Canonical publisher name…"
                        value={mergePubTarget}
                        onChange={(e) => setMergePubTarget(e.target.value)}
                      />
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={!mergePubTarget.trim()}
                        onClick={() => mergePublisherNames(Array.from(selectedPubs), mergePubTarget)}
                      >
                        <Merge size={13} /> Combine / Rename
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() => { setSelectedPubs(new Set()); setMergePubTarget(''); }}
                      >
                        Clear
                      </button>
                    </div>
                  )}
                </div>

                <div className="data-table-wrap" style={{ maxHeight: 460, overflowY: 'auto' }}>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th style={{ width: 34 }}><span className="sr-only">Select</span></th>
                        <th>Publisher</th>
                        <th style={{ width: 100, textAlign: 'right' }}>Assets</th>
                        <th style={{ width: 130, textAlign: 'right' }}>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {publishers.map((p) => (
                        <tr key={p.name}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`Select publisher ${p.name}`}
                              checked={selectedPubs.has(p.name)}
                              onChange={() => togglePubSelect(p.name)}
                            />
                          </td>
                          <td style={{ fontWeight: 500 }}>{p.name}</td>
                          <td className="mono" style={{ textAlign: 'right' }}>
                            <Link to={`/?publisher=${encodeURIComponent(p.name)}`} style={{ color: 'var(--cyan)' }}>
                              {p.asset_count}
                            </Link>
                          </td>
                          <td style={{ textAlign: 'right' }}>
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => setRenamePubTarget(p.name)}
                            >
                              Rename
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {taxSub === 'tags' && (
            <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
                <input
                  className="input"
                  aria-label="Filter tags"
                  style={{ flex: 1, minWidth: 200 }}
                  placeholder="Filter tags…"
                  value={tagSearch}
                  onChange={(e) => setTagSearch(e.target.value)}
                />
                {selectedTags.size > 0 && (
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <span className="badge badge-cyan">{selectedTags.size} selected</span>
                    <input
                      className="input"
                      aria-label="Target tag name"
                      style={{ width: 200 }}
                      placeholder="Target tag name…"
                      value={mergeTagTarget}
                      onChange={(e) => setMergeTagTarget(e.target.value)}
                    />
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={!mergeTagTarget.trim()}
                      onClick={() => mergeTagIds(Array.from(selectedTags), mergeTagTarget)}
                    >
                      <Merge size={13} /> Merge / Rename
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      onClick={() => { setSelectedTags(new Set()); setMergeTagTarget(''); }}
                    >
                      Clear
                    </button>
                  </div>
                )}
              </div>

              <div className="data-table-wrap" style={{ maxHeight: 480, overflowY: 'auto' }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th style={{ width: 34 }}><span className="sr-only">Select</span></th>
                      <th>Tag</th>
                      <th style={{ width: 100, textAlign: 'right' }}>Assets</th>
                      <th style={{ width: 180, textAlign: 'right' }}>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tags
                      .filter((t) => !tagSearch.trim() || t.name.toLowerCase().includes(tagSearch.trim().toLowerCase()))
                      .slice(0, 250)
                      .map((t) => (
                        <tr key={t.id}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`Select tag ${t.name}`}
                              checked={selectedTags.has(t.id)}
                              onChange={() => toggleTagSelect(t.id)}
                            />
                          </td>
                          <td><span className="badge badge-neutral">#{t.name}</span></td>
                          <td className="mono" style={{ textAlign: 'right' }}>{t.asset_count || 0}</td>
                          <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                            <button
                              type="button"
                              className="btn btn-sm"
                              style={{ marginRight: 6 }}
                              onClick={() => setRenameTagTarget(t)}
                            >
                              Rename
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger btn-icon"
                              aria-label={`Delete tag ${t.name}`}
                              onClick={() =>
                                setConfirmState({
                                  title: 'Delete Tag',
                                  message: `Delete tag "#${t.name}" from all ${t.asset_count || 0} asset(s)?`,
                                  confirmLabel: 'Delete Tag',
                                  danger: true,
                                  onConfirm: async () => {
                                    try {
                                      await api(`/api/tags/${t.id}`, { method: 'DELETE' });
                                      notify(`Deleted tag #${t.name}`, 'info');
                                      loadTags();
                                    } catch (err: any) {
                                      notify(err.message || 'Failed deleting tag', 'error');
                                    }
                                  },
                                })
                              }
                            >
                              <Trash2 size={13} />
                            </button>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {taxSub === 'categories' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <form
                className="panel"
                style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 10, alignItems: 'end' }}
                onSubmit={async (e) => {
                  e.preventDefault();
                  try {
                    await api('/api/categories', { method: 'POST', body: JSON.stringify(newCat) });
                    setNewCat({ name: '', color: '#38bdf8', description: '' });
                    notify('Category created', 'success');
                    loadCategories();
                  } catch (err: any) {
                    notify(err.message || 'Failed creating category', 'error');
                  }
                }}
              >
                <div className="field">
                  <label htmlFor="new-cat-name">Category Name</label>
                  <input id="new-cat-name" className="input" value={newCat.name} onChange={(e) => setNewCat({ ...newCat, name: e.target.value })} required />
                </div>
                <div className="field">
                  <label htmlFor="new-cat-color">Color</label>
                  <input id="new-cat-color" className="input" type="color" style={{ height: 36, padding: 2 }} value={newCat.color} onChange={(e) => setNewCat({ ...newCat, color: e.target.value })} />
                </div>
                <div className="field">
                  <label htmlFor="new-cat-desc">Description</label>
                  <input id="new-cat-desc" className="input" value={newCat.description} onChange={(e) => setNewCat({ ...newCat, description: e.target.value })} />
                </div>
                <button type="submit" className="btn btn-primary"><Plus size={14} /> Add</button>
              </form>

              <div className="data-table-wrap">
                <table className="data-table">
                  <thead><tr><th>Category</th><th>Description</th><th style={{ textAlign: 'right' }}>Assets</th><th style={{ textAlign: 'right' }}>Action</th></tr></thead>
                  <tbody>
                    {categories.map((c) => (
                      <tr key={c.id}>
                        <td>
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontWeight: 600 }}>
                            <span className="filter-dot" style={{ background: c.color }} /> {c.name}
                          </span>
                        </td>
                        <td style={{ color: 'var(--text-secondary)', fontSize: 12.5 }}>{c.description}</td>
                        <td className="mono" style={{ textAlign: 'right' }}>{c.asset_count || 0}</td>
                        <td style={{ textAlign: 'right' }}>
                          {!c.is_system ? (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger btn-icon"
                              aria-label={`Delete category ${c.name}`}
                              onClick={() =>
                                setConfirmState({
                                  title: 'Delete Category',
                                  message: `Delete category "${c.name}"? Affected assets will become uncategorized.`,
                                  confirmLabel: 'Delete Category',
                                  danger: true,
                                  onConfirm: async () => {
                                    try {
                                      await api(`/api/categories/${c.id}`, { method: 'DELETE' });
                                      notify(`Deleted category ${c.name}`, 'info');
                                      loadCategories();
                                    } catch (err: any) {
                                      notify(err.message || 'Failed deleting category', 'error');
                                    }
                                  },
                                })
                              }
                            >
                              <Trash2 size={13} />
                            </button>
                          ) : (
                            <span className="badge badge-neutral">System</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      {tab === 'users' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <h2 style={{ margin: 0, fontSize: 16 }}>Access &amp; Sign-In Policy</h2>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 14 }}>
              <div
                style={{
                  padding: '14px 16px',
                  background: 'var(--bg-input)',
                  border: `1px solid ${authRequired ? 'var(--border-default)' : 'rgba(245, 158, 11, 0.45)'}`,
                  borderRadius: 'var(--radius-sm)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 14,
                  flexWrap: 'wrap',
                }}
              >
                <div style={{ flex: '1 1 180px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
                    <span style={{ fontWeight: 600, fontSize: 13.5 }}>Require Login</span>
                    <span className={`badge ${authRequired ? 'badge-success' : 'badge-accent'}`}>
                      {authRequired ? 'Required' : 'No-Login Mode'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
                    {authRequired
                      ? 'Users must sign in with an account or Bearer token to browse or download.'
                      : 'Depot opens straight into the Library for everyone on this network.'}
                  </div>
                </div>
                <button
                  type="button"
                  className={`btn btn-sm ${authRequired ? '' : 'btn-primary'}`}
                  onClick={() => {
                    if (authRequired) {
                      if (noLoginRole === 'admin') {
                        setConfirmState({
                          title: 'Enable Open Admin No-Login Mode?',
                          message:
                            'No-Login Visitor Access is currently set to Open Admin. Anyone who can reach Depot will have full Administrator access without signing in.',
                          confirmLabel: 'Enable No-Login Mode',
                          danger: true,
                          onConfirm: () => toggleRequireLogin(false),
                        });
                      } else {
                        toggleRequireLogin(false);
                      }
                    } else {
                      toggleRequireLogin(true);
                    }
                  }}
                >
                  {authRequired ? 'Switch to No-Login' : 'Require Login'}
                </button>
              </div>

              <div
                style={{
                  padding: '14px 16px',
                  background: 'var(--bg-input)',
                  border: `1px solid ${!authRequired && noLoginRole === 'admin' ? 'rgba(245, 158, 11, 0.45)' : 'var(--border-default)'}`,
                  borderRadius: 'var(--radius-sm)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 14,
                  flexWrap: 'wrap',
                  opacity: authRequired ? 0.72 : 1,
                }}
              >
                <div style={{ flex: '1 1 180px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
                    <span style={{ fontWeight: 600, fontSize: 13.5 }}>No-Login Visitor Access</span>
                    <span className={`badge ${noLoginRole === 'admin' ? 'badge-accent' : 'badge-cyan'}`}>
                      {noLoginRole === 'admin' ? 'Open Admin (Solo)' : 'Read-Only Visitors'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
                    {noLoginRole === 'user'
                      ? 'Visitors can browse and download only. Editing, collections, and backend options stay hidden behind the Admin password.'
                      : 'Solo convenience mode: anyone on the network opens straight into full Admin without signing in.'}
                  </div>
                </div>
                <button
                  type="button"
                  className={`btn btn-sm ${noLoginRole === 'admin' ? 'btn-primary' : ''}`}
                  onClick={() => {
                    if (noLoginRole === 'user') {
                      setConfirmState({
                        title: 'Switch to Open Admin?',
                        message:
                          'In Open Admin mode, every visitor who reaches Depot in No-Login Mode gets full Administrator privileges (including Storage, Settings, and User Management) without entering a password. Only use this for a solo single-user setup.',
                        confirmLabel: 'Enable Open Admin',
                        danger: true,
                        onConfirm: () => setNoLoginRoleSetting('admin'),
                      });
                    } else {
                      setNoLoginRoleSetting('user');
                    }
                  }}
                >
                  {noLoginRole === 'admin' ? 'Lock Behind Admin Pass' : 'Switch to Open Admin'}
                </button>
              </div>

              <div
                style={{
                  padding: '14px 16px',
                  background: 'var(--bg-input)',
                  border: `1px solid ${allowSelfRegistration ? 'rgba(16, 185, 129, 0.4)' : 'var(--border-default)'}`,
                  borderRadius: 'var(--radius-sm)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 14,
                  flexWrap: 'wrap',
                }}
              >
                <div style={{ flex: '1 1 180px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
                    <span style={{ fontWeight: 600, fontSize: 13.5 }}>&ldquo;New User&rdquo; Sign-Up</span>
                    <span className={`badge ${allowSelfRegistration ? 'badge-success' : 'badge-neutral'}`}>
                      {allowSelfRegistration ? 'Open' : 'Closed'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
                    {allowSelfRegistration
                      ? 'Sign-in screen shows a New User tab. New accounts receive standard user role.'
                      : 'Only administrators can create new accounts.'}
                  </div>
                </div>
                <button
                  type="button"
                  className={`btn btn-sm ${allowSelfRegistration ? '' : 'btn-primary'}`}
                  onClick={async () => {
                    try {
                      await api('/api/auth/access-settings', {
                        method: 'PATCH',
                        body: JSON.stringify({ allow_self_registration: !allowSelfRegistration }),
                      });
                      await refreshAuthConfig();
                      notify(
                        !allowSelfRegistration
                          ? 'New User sign-up tab enabled on Sign-In screen'
                          : 'New User self-registration disabled',
                        'success'
                      );
                    } catch (err: any) {
                      notify(err.message || 'Failed updating registration setting', 'error');
                    }
                  }}
                >
                  {allowSelfRegistration ? 'Disable Sign-Up' : 'Enable Sign-Up'}
                </button>
              </div>
            </div>
          </div>

          <form className="panel" onSubmit={createUser} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10, alignItems: 'end' }}>
            <div className="field"><label htmlFor="nu-user">Username</label><input id="nu-user" className="input" value={newUser.username} onChange={(e) => setNewUser({ ...newUser, username: e.target.value })} required /></div>
            <div className="field"><label htmlFor="nu-name">Display Name</label><input id="nu-name" className="input" value={newUser.display_name} onChange={(e) => setNewUser({ ...newUser, display_name: e.target.value })} required /></div>
            <div className="field"><label htmlFor="nu-email">Email</label><input id="nu-email" className="input" type="email" value={newUser.email} onChange={(e) => setNewUser({ ...newUser, email: e.target.value })} required /></div>
            <div className="field"><label htmlFor="nu-pass">Password (8+)</label><input id="nu-pass" className="input" type="password" value={newUser.password} onChange={(e) => setNewUser({ ...newUser, password: e.target.value })} required minLength={8} /></div>
            <div className="field"><label htmlFor="nu-role">Role</label><select id="nu-role" className="select" value={newUser.role} onChange={(e) => setNewUser({ ...newUser, role: e.target.value })}><option value="user">User</option><option value="admin">Admin</option></select></div>
            <button type="submit" className="btn btn-primary"><UserPlus size={14} /> Add User</button>
          </form>

          <div className="data-table-wrap">
            <table className="data-table">
              <thead><tr><th>Username</th><th>Name</th><th>Email</th><th>Role</th><th>Status</th><th>Last Login</th><th style={{ textAlign: 'right' }}>Actions</th></tr></thead>
              <tbody>
                {users.map((u) => {
                  const isSelf = u.id === user?.id;
                  return (
                    <tr key={u.id}>
                      <td className="mono">{u.username}</td>
                      <td>{u.display_name}</td>
                      <td>{u.email}</td>
                      <td><span className="badge badge-accent">{u.role}</span></td>
                      <td><span className={`badge ${u.is_active ? 'badge-success' : 'badge-danger'}`}>{u.is_active ? 'Active' : 'Disabled'}</span></td>
                      <td>{formatRelativeTime(u.last_login_at)}</td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          style={{ marginRight: 6 }}
                          onClick={() => setPwResetTarget(u)}
                        >
                          Reset Password
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost"
                          style={{ marginRight: 4 }}
                          disabled={isSelf && u.role === 'admin'}
                          title={isSelf && u.role === 'admin' ? 'Cannot demote your own admin account' : undefined}
                          onClick={() => {
                            const nextRole = u.role === 'admin' ? 'user' : 'admin';
                            const doChange = async () => {
                              try {
                                await api(`/api/users/${u.id}`, {
                                  method: 'PATCH',
                                  body: JSON.stringify({ role: nextRole }),
                                });
                                const r = await api<{ items: User[] }>('/api/users');
                                setUsers(r.items);
                                notify(`${u.username} role set to ${nextRole}`, 'success');
                              } catch (err: any) {
                                notify(err.message || 'Failed updating user role', 'error');
                              }
                            };
                            if (nextRole === 'user') {
                              setConfirmState({
                                title: 'Demote Administrator?',
                                message: `Remove administrator privileges from "${u.username}"?`,
                                confirmLabel: 'Make User',
                                danger: true,
                                onConfirm: doChange,
                              });
                            } else {
                              doChange();
                            }
                          }}
                        >
                          {u.role === 'admin' ? 'Make User' : 'Make Admin'}
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          disabled={isSelf && u.is_active}
                          title={isSelf && u.is_active ? 'Cannot disable your own active account' : undefined}
                          onClick={() => {
                            const nextActive = !u.is_active;
                            const doToggle = async () => {
                              try {
                                await api(`/api/users/${u.id}`, {
                                  method: 'PATCH',
                                  body: JSON.stringify({ is_active: nextActive }),
                                });
                                const r = await api<{ items: User[] }>('/api/users');
                                setUsers(r.items);
                                notify(`${u.username} ${nextActive ? 'enabled' : 'disabled'}`, 'info');
                              } catch (err: any) {
                                notify(err.message || 'Failed updating user status', 'error');
                              }
                            };
                            if (!nextActive) {
                              setConfirmState({
                                title: 'Disable Account?',
                                message: `Disable "${u.username}" so they can no longer sign in?`,
                                confirmLabel: 'Disable User',
                                danger: true,
                                onConfirm: doToggle,
                              });
                            } else {
                              doToggle();
                            }
                          }}
                        >
                          {u.is_active ? 'Disable' : 'Enable'}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'network' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <Globe size={17} color={network?.is_exposed_now ? '#38bdf8' : 'var(--text-secondary)'} />
                <h2 style={{ margin: 0, fontSize: 16 }}>Network &amp; LAN Access</h2>
                {network && (
                  <span className={`badge ${network.is_exposed_now ? 'badge-cyan' : 'badge-neutral'}`}>
                    {network.is_exposed_now
                      ? `Exposed on LAN (${network.effective_host}:${network.effective_port})`
                      : `Localhost Only (${network.effective_host}:${network.effective_port})`}
                  </span>
                )}
                {networkReconnecting && <span className="badge badge-accent">Rebinding server…</span>}
                {!networkReconnecting && network?.restart_required && (
                  <span className="badge badge-accent">Restart Pending</span>
                )}
              </div>
              <button
                type="button"
                className={`btn btn-sm ${network?.expose_to_lan ? '' : 'btn-primary'}`}
                disabled={!network || networkBusy || networkReconnecting}
                onClick={toggleExposeLan}
              >
                {networkReconnecting
                  ? 'Restarting…'
                  : network?.expose_to_lan
                    ? 'Restrict to Localhost'
                    : 'Enable LAN Access'}
              </button>
            </div>

            <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
              {network?.expose_to_lan
                ? `Depot listens on all local network interfaces (0.0.0.0:${network.effective_port}) so teammates on the same LAN can browse and download assets.`
                : `Depot only accepts connections from this computer (127.0.0.1:${network?.effective_port ?? 8000}). Enable LAN access to share Depot with teammates on your internal network.`}
              {network && !network.can_auto_restart && (
                <span style={{ color: '#fcd34d' }}>
                  {' '}Start Depot with <code className="mono">run_server.py</code> or <code className="mono">scripts\start-prod.ps1</code> to enable live host and port switching without manual restarts.
                </span>
              )}
            </div>

            {(user?.must_change_password || (!authRequired && noLoginRole === 'admin')) && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'flex-start',
                  gap: 10,
                  padding: '10px 13px',
                  borderRadius: 'var(--radius-sm)',
                  background: 'rgba(245, 158, 11, 0.1)',
                  border: '1px solid rgba(245, 158, 11, 0.35)',
                  color: '#fcd34d',
                  fontSize: 12.5,
                  lineHeight: 1.45,
                }}
              >
                <AlertTriangle size={15} style={{ flexShrink: 0, marginTop: 2 }} />
                <div>
                  <strong>Security notice:</strong>{' '}
                  {user?.must_change_password && !authRequired && noLoginRole === 'admin'
                    ? 'You are still using the default admin password and Open Admin No-Login Mode is active. Anyone on your LAN has full Admin access until you lock visitors to Read-Only and change the password.'
                    : !authRequired && noLoginRole === 'admin'
                      ? 'Open Admin No-Login Mode is active — anyone on your LAN can access Admin controls without a password. Switch Visitor Access to Read-Only Visitors if sharing Depot with a team.'
                      : 'You are still using the default admin password. Change it from your profile menu before sharing Depot over LAN.'}
                </div>
              </div>
            )}
          </div>

          <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              <div>
                <h2 style={{ margin: '0 0 4px', fontSize: 16 }}>Server Port</h2>
                <div style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>
                  Currently listening on{' '}
                  <code className="mono">{network ? `${network.effective_host}:${network.effective_port}` : '…'}</code>.
                  Changing the port automatically restarts Depot and redirects your browser.
                </div>
              </div>
            </div>

            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <label htmlFor="server-port-input" className="sr-only">Server TCP port</label>
              <input
                id="server-port-input"
                type="number"
                className="input mono"
                min={1}
                max={65535}
                style={{ width: 130 }}
                value={portInput}
                disabled={!network || networkBusy || networkReconnecting}
                onChange={(e) => setPortInput(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={
                  !network ||
                  networkBusy ||
                  networkReconnecting ||
                  Number(portInput.trim()) === network.effective_port ||
                  !Number.isInteger(Number(portInput.trim())) ||
                  Number(portInput.trim()) < 1 ||
                  Number(portInput.trim()) > 65535
                }
                onClick={applyPort}
              >
                {networkReconnecting ? 'Switching…' : 'Apply Port'}
              </button>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>Presets:</span>
                {PORT_PRESETS.map((p) => (
                  <button
                    key={p}
                    type="button"
                    className={`badge ${Number(portInput) === p ? 'badge-accent' : 'badge-neutral'}`}
                    style={{ cursor: 'pointer', minHeight: 26, padding: '3px 9px' }}
                    onClick={() => setPortInput(String(p))}
                  >
                    {p}
                  </button>
                ))}
              </div>
            </div>

            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              Recommended range: <code className="mono">1024–65535</code>. If you use Windows Defender Firewall for LAN access, re-run the updated firewall rule below for the new port.
            </div>
          </div>

          {network && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 14 }}>
              <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <h2 style={{ margin: 0, fontSize: 15 }}>LAN URLs</h2>
                {network.lan_urls.length === 0 ? (
                  <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>No non-loopback network interfaces detected.</div>
                ) : (
                  network.lan_urls.map((entry) => (
                    <div
                      key={entry.url}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: 8,
                        padding: '6px 9px',
                        background: 'var(--bg-input)',
                        border: '1px solid var(--border-subtle)',
                        borderRadius: 'var(--radius-sm)',
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{entry.label}</div>
                        <a
                          href={entry.url}
                          target="_blank"
                          rel="noreferrer"
                          className="mono"
                          style={{ fontSize: 12.5, color: 'var(--cyan)', overflowWrap: 'anywhere' }}
                        >
                          {entry.url}
                        </a>
                      </div>
                      <button
                        type="button"
                        className="btn btn-sm"
                        style={{ flexShrink: 0 }}
                        onClick={() => copyText(entry.url, entry.url, entry.url)}
                      >
                        {copiedKey === entry.url ? <Check size={12} /> : <Copy size={12} />}
                        {copiedKey === entry.url ? 'Copied' : 'Copy'}
                      </button>
                    </div>
                  ))
                )}
              </div>

              <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <h2 style={{ display: 'flex', alignItems: 'center', gap: 6, margin: 0, fontSize: 15 }}>
                  <Terminal size={14} /> Windows Firewall Setup
                </h2>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.4 }}>
                  If other PCs on your LAN cannot connect, run this once in an <strong>Administrator PowerShell</strong> prompt (or run{' '}
                  <code className="mono">.\scripts\allow-lan-firewall.ps1 -Port {network.configured_port}</code>):
                </div>
                <div className="path-box" style={{ fontSize: 11.5, alignItems: 'center', gap: 8 }}>
                  <span className="mono" style={{ overflowWrap: 'anywhere', whiteSpace: 'pre-wrap' }}>{network.firewall_command}</span>
                  <button
                    type="button"
                    className="btn btn-sm"
                    style={{ flexShrink: 0 }}
                    onClick={() => copyText('fw-cmd', network.firewall_command, 'firewall command')}
                  >
                    {copiedKey === 'fw-cmd' ? <Check size={12} /> : <Copy size={12} />}
                    {copiedKey === 'fw-cmd' ? 'Copied' : 'Copy'}
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {tab === 'ai' && <AiHostsPanel />}

      {tab === 'settings' && (
        <div className="panel">
          <h2 style={{ margin: '0 0 16px', fontSize: 16 }}>Cache &amp; Application Settings</h2>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            {settings.map((s) => {
              const draft = settingDrafts[s.key];
              const isBool = typeof s.value === 'boolean';
              const isNum = typeof s.value === 'number';
              const dirty = String(draft ?? '') !== String(s.value ?? '');
              return (
                <div key={s.key} className="settings-row">
                  <div className="mono" style={{ fontSize: 12.5, overflowWrap: 'anywhere' }}>{s.key}</div>
                  <div style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>{s.description}</div>
                  {isBool ? (
                    <>
                      <span className={`badge ${s.value ? 'badge-success' : 'badge-neutral'}`} style={{ justifySelf: 'start' }}>
                        {s.value ? 'Enabled' : 'Disabled'}
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => toggleBooleanSetting(s.key, !s.value)}
                      >
                        {s.value ? 'Disable' : 'Enable'}
                      </button>
                    </>
                  ) : (
                    <>
                      <input
                        className="input mono"
                        type={isNum ? 'number' : 'text'}
                        step={isNum ? 'any' : undefined}
                        min={isNum ? 0 : undefined}
                        aria-label={s.key}
                        value={draft ?? ''}
                        onChange={(e) => setSettingDrafts((prev) => ({ ...prev, [s.key]: e.target.value }))}
                      />
                      <button
                        type="button"
                        className={`btn btn-sm ${dirty ? 'btn-primary' : ''}`}
                        disabled={!dirty}
                        onClick={() => saveTypedSetting(s.key, s.value)}
                      >
                        Save
                      </button>
                    </>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {tab === 'audit' && (
        <div className="data-table-wrap">
          <table className="data-table">
            <thead><tr><th>Time</th><th>User</th><th>Action</th><th>Resource</th><th>IP</th></tr></thead>
            <tbody>
              {audit.map((a) => (
                <tr key={a.id}>
                  <td style={{ whiteSpace: 'nowrap', color: 'var(--text-secondary)' }}>{formatRelativeTime(a.created_at)}</td>
                  <td className="mono">{a.username || 'system'}</td>
                  <td><span className="badge badge-neutral">{a.action}</span></td>
                  <td className="mono" style={{ fontSize: 11.5 }}>{a.resource_type}:{a.resource_id || ''}</td>
                  <td className="mono" style={{ fontSize: 11.5 }}>{a.ip_address || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Masked Password Reset Modal */}
      <PasswordResetModal
        open={Boolean(pwResetTarget)}
        onClose={() => setPwResetTarget(null)}
        username={pwResetTarget?.username || ''}
        onSubmit={async (newPassword) => {
          if (!pwResetTarget) return;
          await api(`/api/users/${pwResetTarget.id}`, {
            method: 'PATCH',
            body: JSON.stringify({ password: newPassword }),
          });
          await refreshUser();
          notify(`Password updated for ${pwResetTarget.username}`, 'success');
        }}
      />

      {/* Publisher Rename / Merge Modal */}
      <RenameModal
        open={Boolean(renamePubTarget)}
        onClose={() => setRenamePubTarget(null)}
        title="Rename or Merge Publisher"
        label={`Rename or merge "${renamePubTarget || ''}" into:`}
        initialValue={renamePubTarget || ''}
        confirmLabel="Apply"
        onSubmit={async (nextName) => {
          if (!renamePubTarget || nextName === renamePubTarget) return;
          await mergePublisherNames([renamePubTarget], nextName);
        }}
      />

      {/* Tag Rename / Merge Modal */}
      <RenameModal
        open={Boolean(renameTagTarget)}
        onClose={() => setRenameTagTarget(null)}
        title="Rename or Merge Tag"
        label={`Rename or merge tag "#${renameTagTarget?.name || ''}" into:`}
        initialValue={renameTagTarget?.name || ''}
        confirmLabel="Apply"
        onSubmit={async (nextName) => {
          if (!renameTagTarget || nextName === renameTagTarget.name) return;
          await mergeTagIds([renameTagTarget.id], nextName);
        }}
      />

      {/* Issue Center Edit URL Modal */}
      <RenameModal
        open={Boolean(editLinkTarget)}
        onClose={() => setEditLinkTarget(null)}
        title={`Edit Link URL — ${editLinkTarget?.asset_title || ''}`}
        label="Marketplace or reference URL (https://...)"
        initialValue={editLinkTarget?.url || ''}
        placeholder="https://www.fab.com/listings/..."
        confirmLabel="Save URL"
        onSubmit={async (nextUrl) => {
          if (!editLinkTarget) return;
          await api(`/api/admin/links/${editLinkTarget.link_id}`, {
            method: 'PATCH',
            body: JSON.stringify({ url: nextUrl }),
          });
          notify('Link URL updated and reset to pending', 'success');
          loadIssues();
        }}
      />

      {/* Shared Confirmation Dialog */}
      <ConfirmDialog
        open={Boolean(confirmState)}
        onClose={() => setConfirmState(null)}
        onConfirm={async () => {
          if (!confirmState) return;
          const fn = confirmState.onConfirm;
          setConfirmState(null);
          await fn();
        }}
        title={confirmState?.title || ''}
        message={confirmState?.message || ''}
        confirmLabel={confirmState?.confirmLabel}
        danger={confirmState?.danger}
      />
    </div>
  );
};
