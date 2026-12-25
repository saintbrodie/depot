import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Box,
  Camera,
  Check,
  Cpu,
  FolderOpen,
  Globe,
  HardDrive,
  Layers,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  Server,
  Sparkles,
  Trash2,
  Wifi,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import {
  AI_PROVIDER_PRESETS,
  AiHostRecord,
  AiProbeResponse,
  AiProviderKey,
  formatAiProvider,
} from '../components/AiHostsPanel';
import { FolderBrowserModal } from '../components/FolderBrowserModal';

interface AddedLib {
  id: string;
  name: string;
  library_type: string;
  root_path: string;
}

interface NetworkState {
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
  restarting?: boolean;
}

const LIBRARY_PRESETS = [
  {
    value: 'automatic',
    label: 'All Assets',
    desc: 'Photos, videos, 3D, audio, docs & packs',
    icon: Layers,
  },
  {
    value: 'unreal',
    label: 'Unreal Engine',
    desc: 'UE packs, VaultCache & .uproject',
    icon: Box,
  },
  {
    value: 'photography',
    label: 'Photography',
    desc: 'RAW, JPEG, PNG & XMP sidecars',
    icon: Camera,
  },
];

function folderBasename(p: string): string {
  const trimmed = p.replace(/[\\/]+$/, '');
  const parts = trimmed.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || '';
}

export const SetupWizardPage: React.FC = () => {
  const {
    authRequired: initialAuthReq,
    noLoginRole: initialNoLoginRole,
    markSetupComplete,
    refreshAuthConfig,
    notify,
  } = useAuth();
  const navigate = useNavigate();

  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);

  // Step 1 — Access, LAN & optional password change
  const [requireLogin, setRequireLogin] = useState(initialAuthReq);
  const [openRole, setOpenRole] = useState<'user' | 'admin'>(initialNoLoginRole);
  const [initialNetwork, setInitialNetwork] = useState<NetworkState | null>(null);
  const [exposeToLan, setExposeToLan] = useState(false);
  const [portInput, setPortInput] = useState('8000');
  const [showPwChange, setShowPwChange] = useState(false);
  const [curPw, setCurPw] = useState('');
  const [newPw, setNewPw] = useState('');

  // Step 2 — Add libraries
  const [addedLibs, setAddedLibs] = useState<AddedLib[]>([]);
  const [folderPath, setFolderPath] = useState('');
  const [libName, setLibName] = useState('');
  const [nameTouched, setNameTouched] = useState(false);
  const [libType, setLibType] = useState('automatic');
  const [browseOpen, setBrowseOpen] = useState(false);
  const [pathStatus, setPathStatus] = useState<'idle' | 'checking' | 'ok' | 'error'>('idle');
  const [pathMessage, setPathMessage] = useState('');
  const [addBusy, setAddBusy] = useState(false);
  const [startScanOnFinish, setStartScanOnFinish] = useState(true);

  // Step 3 — AI & Models (optional)
  const [aiHosts, setAiHosts] = useState<AiHostRecord[]>([]);
  const [aiProvider, setAiProvider] = useState<AiProviderKey>('ollama');
  const [aiName, setAiName] = useState('Local Ollama');
  const [aiNameTouched, setAiNameTouched] = useState(false);
  const [aiUrl, setAiUrl] = useState('http://127.0.0.1:11434');
  const [aiProbeBusy, setAiProbeBusy] = useState(false);
  const [aiProbeResult, setAiProbeResult] = useState<AiProbeResponse | null>(null);
  const [aiProbeError, setAiProbeError] = useState('');
  const [aiModels, setAiModels] = useState<string[]>([]);
  const [aiEmbedModel, setAiEmbedModel] = useState('');
  const [aiVisionModel, setAiVisionModel] = useState('');
  const [aiSaveBusy, setAiSaveBusy] = useState(false);

  // Step 4 — Finish (external provider metadata lookup defaults off pending authorization)
  const [enrichEnabled, setEnrichEnabled] = useState(false);
  const [finishBusy, setFinishBusy] = useState(false);
  const [stepError, setStepError] = useState('');

  // Load existing libraries, AI hosts, and network settings if revisiting /setup
  useEffect(() => {
    api<{ items: AddedLib[] }>('/api/libraries')
      .then((res) => {
        if (Array.isArray(res.items) && res.items.length > 0) setAddedLibs(res.items);
      })
      .catch(() => {});
    api<{ items: AiHostRecord[] }>('/api/ai/hosts')
      .then((res) => {
        if (Array.isArray(res.items) && res.items.length > 0) setAiHosts(res.items);
      })
      .catch(() => {});
    api<NetworkState>('/api/admin/network')
      .then((net) => {
        setInitialNetwork(net);
        setExposeToLan(Boolean(net.expose_to_lan));
        setPortInput(String(net.configured_port ?? net.effective_port ?? 8000));
      })
      .catch(() => {});
  }, []);

  // Debounced live folder check when folderPath changes
  useEffect(() => {
    const trimmed = folderPath.trim();
    if (!trimmed) {
      setPathStatus('idle');
      setPathMessage('');
      return;
    }
    const timer = setTimeout(async () => {
      setPathStatus('checking');
      try {
        const res = await api<{ accessible: boolean; entry_count?: number; error?: string }>('/api/libraries/test-path', {
          method: 'POST',
          body: JSON.stringify({ root_path: trimmed }),
        });
        if (res.accessible) {
          setPathStatus('ok');
          const count = typeof res.entry_count === 'number' ? ` · ${res.entry_count.toLocaleString()} items` : '';
          setPathMessage(`Folder ready${count}`);
        } else {
          setPathStatus('error');
          setPathMessage(res.error || 'Folder is not accessible');
        }
      } catch (err: any) {
        setPathStatus('error');
        setPathMessage(err.message || 'Could not check folder');
      }
    }, 350);
    return () => clearTimeout(timer);
  }, [folderPath]);

  const handleSelectFolder = (selected: string) => {
    setFolderPath(selected);
    if (!nameTouched || !libName.trim()) {
      const base = folderBasename(selected);
      if (base) setLibName(base);
    }
  };

  const handleAddLibrary = async (e: React.FormEvent) => {
    e.preventDefault();
    setStepError('');
    if (!folderPath.trim()) {
      setStepError('Choose a folder first.');
      return;
    }
    const finalName = libName.trim() || folderBasename(folderPath.trim()) || 'My Library';
    setAddBusy(true);
    try {
      const created = await api<AddedLib>('/api/libraries', {
        method: 'POST',
        body: JSON.stringify({
          name: finalName,
          library_type: libType,
          root_path: folderPath.trim(),
          access_mode: 'read_only',
          enabled: true,
          discovery_config: libType === 'automatic' ? { exclude_runtime_dirs: true } : undefined,
        }),
      });
      setAddedLibs((prev) => [...prev, created]);
      setFolderPath('');
      setLibName('');
      setNameTouched(false);
      setPathStatus('idle');
      setPathMessage('');
      notify(`Added "${created.name}"`, 'success');
    } catch (err: any) {
      setStepError(err.message || 'Could not add library');
    } finally {
      setAddBusy(false);
    }
  };

  const handleRemoveLibrary = async (lib: AddedLib) => {
    try {
      await api(`/api/libraries/${lib.id}`, { method: 'DELETE' });
      setAddedLibs((prev) => prev.filter((item) => item.id !== lib.id));
    } catch (err: any) {
      notify(err.message || 'Could not remove library', 'error');
    }
  };

  const handleSelectAiProvider = (next: AiProviderKey) => {
    const preset = AI_PROVIDER_PRESETS.find((p) => p.key === next);
    if (!preset) return;
    setAiProvider(next);
    setAiUrl(preset.defaultUrl);
    if (!aiNameTouched) setAiName(preset.defaultName);
    setAiProbeResult(null);
    setAiProbeError('');
    setAiModels([]);
  };

  const handleTestAiEndpoint = async () => {
    const trimmed = aiUrl.trim();
    if (!trimmed) {
      setAiProbeError('Enter a server URL first.');
      return;
    }
    setAiProbeBusy(true);
    setAiProbeError('');
    setAiProbeResult(null);
    try {
      const res = await api<AiProbeResponse>('/api/ai/probe', {
        method: 'POST',
        body: JSON.stringify({ provider: aiProvider, endpoint_url: trimmed, timeout_seconds: 10 }),
      });
      setAiProbeResult(res);
      const names = (res.models || []).map((m) => m.name).filter(Boolean);
      setAiModels(names);
      if (!res.reachable) {
        setAiProbeError(res.error || 'Could not reach server. Make sure it is running and reachable on your LAN.');
      }
    } catch (err: any) {
      setAiProbeError(err.message || 'Could not test server URL.');
    } finally {
      setAiProbeBusy(false);
    }
  };

  const handleAddAiHost = async (e: React.FormEvent) => {
    e.preventDefault();
    setStepError('');
    const finalName = aiName.trim();
    const finalUrl = aiUrl.trim();
    if (finalName.length < 2) {
      setStepError('Enter a server name (at least 2 characters).');
      return;
    }
    if (!finalUrl) {
      setStepError('Enter a server URL.');
      return;
    }
    const models: Record<string, string> = {};
    const ops: string[] = [];
    if (aiEmbedModel.trim()) {
      models.text_embed = aiEmbedModel.trim();
      ops.push('text_embed');
    }
    if (aiVisionModel.trim()) {
      models.vision = aiVisionModel.trim();
      ops.push('vision');
    }
    setAiSaveBusy(true);
    try {
      const created = await api<AiHostRecord>('/api/ai/hosts', {
        method: 'POST',
        body: JSON.stringify({
          name: finalName,
          provider: aiProvider,
          endpoint_url: finalUrl,
          enabled: true,
          paused: false,
          enabled_operations: ops,
          models,
          schedule_mode: 'immediate',
        }),
      });
      setAiHosts((prev) => [...prev, created]);
      setAiEmbedModel('');
      setAiVisionModel('');
      setAiNameTouched(false);
      setAiProbeResult(null);
      setAiProbeError('');
      setAiModels([]);
      const preset = AI_PROVIDER_PRESETS.find((p) => p.key === aiProvider);
      if (preset) setAiName(preset.defaultName);
      notify(`Connected "${created.name}"`, 'success');
    } catch (err: any) {
      setStepError(err.message || 'Could not add AI server');
    } finally {
      setAiSaveBusy(false);
    }
  };

  const handleRemoveAiHost = async (host: AiHostRecord) => {
    try {
      await api(`/api/ai/hosts/${host.id}`, { method: 'DELETE' });
      setAiHosts((prev) => prev.filter((item) => item.id !== host.id));
    } catch (err: any) {
      notify(err.message || 'Could not remove AI server', 'error');
    }
  };

  const parsedPort = Number(portInput.trim());
  const portValid = Number.isInteger(parsedPort) && parsedPort >= 1 && parsedPort <= 65535;
  const networkChanged =
    Boolean(initialNetwork) &&
    (exposeToLan !== Boolean(initialNetwork?.expose_to_lan) ||
      (portValid && parsedPort !== (initialNetwork?.configured_port ?? initialNetwork?.effective_port)));

  const previewLanUrls = (initialNetwork?.lan_urls || []).map((entry) => {
    if (!portValid) return entry;
    try {
      const u = new URL(entry.url);
      u.port = String(parsedPort);
      return { ...entry, url: u.toString().replace(/\/$/, '') };
    } catch {
      return entry;
    }
  });

  const handleFinish = async (skip = false) => {
    setStepError('');
    if (!skip && exposeToLan && !portValid) {
      setStepError('Port must be a whole number between 1 and 65535.');
      return;
    }
    setFinishBusy(true);
    try {
      const payload: Record<string, unknown> = {
        auth_required: requireLogin,
        no_login_role: requireLogin ? 'user' : openRole,
        enrich_enabled: enrichEnabled,
        scan_library_ids: !skip && startScanOnFinish ? addedLibs.map((l) => l.id) : [],
      };
      if (!skip && showPwChange && newPw.trim()) {
        if (newPw.length < 8) {
          setStepError('New password must be at least 8 characters.');
          setFinishBusy(false);
          return;
        }
        payload.current_password = curPw;
        payload.new_password = newPw;
      }
      const res = await api<{ queued_scans?: string[] }>('/api/setup/complete', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      markSetupComplete();
      await refreshAuthConfig();

      // Apply LAN/port preferences if modified during onboarding
      let redirected = false;
      if (!skip && networkChanged && initialNetwork) {
        try {
          const netRes = await api<NetworkState>('/api/admin/network', {
            method: 'PATCH',
            body: JSON.stringify({
              expose_to_lan: exposeToLan,
              port: portValid ? parsedPort : initialNetwork.configured_port,
              auto_restart: true,
            }),
          });
          if (netRes.restarting && portValid && parsedPort !== initialNetwork.effective_port) {
            const newOrigin = `${window.location.protocol}//${window.location.hostname}:${parsedPort}`;
            notify(`Applying port ${parsedPort} — opening Depot…`, 'info');
            const deadline = Date.now() + 18000;
            await new Promise((r) => setTimeout(r, 900));
            while (Date.now() < deadline) {
              try {
                const probe = await fetch(`${newOrigin}/api/health`, { mode: 'cors' });
                if (probe.ok) {
                  window.location.assign(`${newOrigin}/`);
                  redirected = true;
                  break;
                }
              } catch {
                // waiting for restart
              }
              await new Promise((r) => setTimeout(r, 500));
            }
          } else if (netRes.restarting) {
            notify('Applying LAN access settings…', 'info');
            const deadline = Date.now() + 15000;
            await new Promise((r) => setTimeout(r, 900));
            while (Date.now() < deadline) {
              try {
                const probe = await fetch('/api/health');
                if (probe.ok) break;
              } catch {
                // waiting for restart
              }
              await new Promise((r) => setTimeout(r, 500));
            }
          } else if (netRes.restart_required) {
            notify('LAN settings saved — restart Depot to apply.', 'info');
          }
        } catch (netErr: any) {
          notify(netErr.message || 'Could not apply LAN settings — you can update them in Admin → Network & LAN.', 'info');
        }
      }

      if (!redirected) {
        if (res.queued_scans && res.queued_scans.length > 0) {
          window.dispatchEvent(new Event('depot:jobs-changed'));
          notify(
            `Setup complete! Scanning ${res.queued_scans.length} librar${res.queued_scans.length === 1 ? 'y' : 'ies'}…`,
            'success'
          );
        } else {
          notify('Setup complete!', 'success');
        }
        navigate('/', { replace: true });
      }
    } catch (err: any) {
      setStepError(err.message || 'Could not finish setup');
    } finally {
      setFinishBusy(false);
    }
  };

  return (
    <div className="login-shell" style={{ padding: '28px 16px' }}>
      <div className="login-card" style={{ maxWidth: 660, width: '100%' }}>
        {/* Header & Wordmark */}
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: 10, marginBottom: 20 }}>
          <img
            src="/depot-wordmark.png?v=2"
            alt="Depot"
            height={44}
            style={{ height: 44, width: 'auto', display: 'block', objectFit: 'contain' }}
          />
          <div>
            <h1 style={{ margin: 0, fontSize: 21, fontWeight: 700 }}>Welcome to Depot</h1>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--text-secondary)' }}>
              Set up your creative asset library in under a minute.
            </p>
          </div>
        </div>

        {/* Step Indicator */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 6, marginBottom: 22 }}>
          {[
            { num: 1, label: 'Access & LAN' },
            { num: 2, label: 'Libraries' },
            { num: 3, label: 'AI & Models' },
            { num: 4, label: 'Finish' },
          ].map((item) => {
            const active = step === item.num;
            const done = step > item.num;
            return (
              <div
                key={item.num}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 5,
                  padding: '7px 8px',
                  borderRadius: 'var(--radius-sm)',
                  border: `1px solid ${active ? 'var(--accent)' : done ? 'rgba(52,211,153,0.4)' : 'var(--border-subtle)'}`,
                  background: active ? 'var(--accent-soft)' : done ? 'rgba(52,211,153,0.08)' : 'var(--bg-input)',
                  fontSize: 12,
                  fontWeight: active ? 600 : 500,
                  color: active ? 'var(--text-primary)' : done ? '#6ee7b7' : 'var(--text-muted)',
                  textAlign: 'center',
                }}
              >
                {done ? <Check size={12} /> : <span>{item.num}.</span>}
                <span>{item.label}</span>
              </div>
            );
          })}
        </div>

        {stepError && (
          <div
            style={{
              background: 'var(--rose-soft)',
              border: '1px solid rgba(244,63,94,0.35)',
              color: '#fda4af',
              padding: '8px 12px',
              borderRadius: 'var(--radius-sm)',
              fontSize: 12.5,
              marginBottom: 14,
            }}
          >
            {stepError}
          </div>
        )}

        {/* Step 1: Access, LAN & Password */}
        {step === 1 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div style={{ fontSize: 13.5, fontWeight: 600 }}>How should people access Depot?</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
              <button
                type="button"
                onClick={() => setRequireLogin(true)}
                style={{
                  textAlign: 'left',
                  padding: 14,
                  borderRadius: 'var(--radius-md)',
                  border: `1px solid ${requireLogin ? 'var(--accent)' : 'var(--border-subtle)'}`,
                  background: requireLogin ? 'var(--accent-soft)' : 'var(--bg-input)',
                  color: 'var(--text-primary)',
                  cursor: 'pointer',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600, marginBottom: 4 }}>
                  <Lock size={15} color="var(--accent)" /> Require Sign-In
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.4 }}>
                  Best for teams and shared networks. Users sign in with an account.
                </div>
              </button>

              <button
                type="button"
                onClick={() => {
                  setRequireLogin(false);
                  setOpenRole('user');
                }}
                style={{
                  textAlign: 'left',
                  padding: 14,
                  borderRadius: 'var(--radius-md)',
                  border: `1px solid ${!requireLogin ? 'var(--accent)' : 'var(--border-subtle)'}`,
                  background: !requireLogin ? 'var(--accent-soft)' : 'var(--bg-input)',
                  color: 'var(--text-primary)',
                  cursor: 'pointer',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600, marginBottom: 4 }}>
                  <Globe size={15} color="var(--cyan)" /> Open Access (No Login)
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.4 }}>
                  Browse instantly on your home or studio network. Admin stays password-protected.
                </div>
              </button>
            </div>

            {/* LAN Sharing */}
            <div
              style={{
                border: '1px solid var(--border-subtle)',
                borderRadius: 'var(--radius-md)',
                background: 'var(--bg-input)',
                padding: 13,
                display: 'flex',
                flexDirection: 'column',
                gap: 10,
              }}
            >
              <label style={{ display: 'flex', alignItems: 'flex-start', gap: 10, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={exposeToLan}
                  onChange={(e) => setExposeToLan(e.target.checked)}
                  style={{ marginTop: 3 }}
                />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13.5, fontWeight: 600 }}>
                    <Wifi size={14} color={exposeToLan ? 'var(--cyan)' : 'var(--text-secondary)'} /> Share on Local Network (LAN)
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 2, lineHeight: 1.4 }}>
                    Allow phones, tablets, and other computers on your home or studio Wi-Fi to open Depot.
                  </div>
                </div>
              </label>

              {exposeToLan && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8, paddingLeft: 24 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <label htmlFor="setup-lan-port" style={{ fontSize: 12, color: 'var(--text-secondary)' }}>Port</label>
                    <input
                      id="setup-lan-port"
                      type="number"
                      min={1}
                      max={65535}
                      className="input mono"
                      style={{ width: 104 }}
                      value={portInput}
                      onChange={(e) => setPortInput(e.target.value)}
                    />
                    {!portValid && <span style={{ fontSize: 12, color: '#fda4af' }}>1–65535</span>}
                  </div>
                  {previewLanUrls.length > 0 && (
                    <div style={{ fontSize: 12, color: 'var(--text-secondary)', display: 'flex', flexDirection: 'column', gap: 3 }}>
                      <span>Devices on your network can open:</span>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                        {previewLanUrls.map((entry) => (
                          <span key={entry.url} className="badge badge-cyan mono" style={{ fontSize: 11.5 }}>
                            {entry.url}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                  <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
                    {initialNetwork?.can_auto_restart === false
                      ? 'Applies on next restart (or restart container in Docker).'
                      : 'Applies automatically when you click Finish (takes 2–3 seconds).'}
                  </div>
                </div>
              )}
            </div>

            <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 12 }}>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ paddingLeft: 0, color: 'var(--text-secondary)' }}
                onClick={() => setShowPwChange((v) => !v)}
              >
                {showPwChange ? 'Hide password change' : 'Change admin password (optional)'}
              </button>
              {showPwChange && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10, marginTop: 10 }}>
                  <div className="field">
                    <label htmlFor="setup-cur-pw">Current Password</label>
                    <input
                      id="setup-cur-pw"
                      type="password"
                      className="input"
                      autoComplete="current-password"
                      value={curPw}
                      onChange={(e) => setCurPw(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="setup-new-pw">New Password (8+ chars)</label>
                    <input
                      id="setup-new-pw"
                      type="password"
                      className="input"
                      autoComplete="new-password"
                      value={newPw}
                      onChange={(e) => setNewPw(e.target.value)}
                    />
                  </div>
                </div>
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 6, flexWrap: 'wrap', gap: 8 }}>
              <button type="button" className="btn btn-ghost" disabled={finishBusy} onClick={() => handleFinish(true)}>
                Skip Setup
              </button>
              <button type="button" className="btn btn-primary" onClick={() => { setStepError(''); setStep(2); }}>
                Next: Add Libraries <ArrowRight size={15} />
              </button>
            </div>
          </div>
        )}

        {/* Step 2: Add Libraries */}
        {step === 2 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <form onSubmit={handleAddLibrary} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="field">
                <label htmlFor="setup-folder">Folder</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input
                    id="setup-folder"
                    className="input mono"
                    style={{ flex: 1, minWidth: 0 }}
                    placeholder="Pick a folder or paste a path…"
                    value={folderPath}
                    onChange={(e) => {
                      const val = e.target.value;
                      setFolderPath(val);
                      if (!nameTouched) setLibName(folderBasename(val));
                    }}
                  />
                  <button type="button" className="btn" onClick={() => setBrowseOpen(true)} style={{ flexShrink: 0 }}>
                    <FolderOpen size={15} /> Browse…
                  </button>
                </div>
                {pathStatus === 'checking' && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
                    <Loader2 size={12} className="spin" /> Checking folder…
                  </div>
                )}
                {pathStatus === 'ok' && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: '#6ee7b7', marginTop: 4 }}>
                    <Check size={12} /> {pathMessage}
                  </div>
                )}
                {pathStatus === 'error' && (
                  <div style={{ fontSize: 12, color: '#fda4af', marginTop: 4 }}>{pathMessage}</div>
                )}
              </div>

              <div className="field">
                <label htmlFor="setup-lib-name">Library Name</label>
                <input
                  id="setup-lib-name"
                  className="input"
                  placeholder="e.g. Studio Assets, Photos, Footage"
                  value={libName}
                  onChange={(e) => {
                    setNameTouched(true);
                    setLibName(e.target.value);
                  }}
                />
              </div>

              <div className="field">
                <label>What&apos;s inside?</label>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 }}>
                  {LIBRARY_PRESETS.map((preset) => {
                    const Icon = preset.icon;
                    const active = libType === preset.value;
                    return (
                      <button
                        key={preset.value}
                        type="button"
                        onClick={() => setLibType(preset.value)}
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
                          <Icon size={14} color={active ? 'var(--accent)' : 'var(--text-secondary)'} /> {preset.label}
                        </div>
                        <div style={{ fontSize: 11.5, color: 'var(--text-muted)', lineHeight: 1.3 }}>{preset.desc}</div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <button type="submit" className="btn" disabled={addBusy || !folderPath.trim()} style={{ alignSelf: 'flex-start' }}>
                {addBusy ? <Loader2 size={14} className="spin" /> : <Plus size={14} />} Add Library
              </button>
            </form>

            {addedLibs.length > 0 && (
              <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--text-secondary)' }}>
                  Added Libraries ({addedLibs.length})
                </div>
                {addedLibs.map((lib) => (
                  <div
                    key={lib.id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      padding: '8px 11px',
                      borderRadius: 'var(--radius-sm)',
                      border: '1px solid var(--border-subtle)',
                      background: 'var(--bg-input)',
                    }}
                  >
                    <div style={{ minWidth: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
                      <HardDrive size={14} color="var(--accent)" style={{ flexShrink: 0 }} />
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: 13, fontWeight: 600 }}>{lib.name}</div>
                        <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-muted)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {lib.root_path}
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      onClick={() => handleRemoveLibrary(lib)}
                      title="Remove library"
                      style={{ flexShrink: 0 }}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                ))}

                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--text-secondary)', marginTop: 4, cursor: 'pointer' }}>
                  <input type="checkbox" checked={startScanOnFinish} onChange={(e) => setStartScanOnFinish(e.target.checked)} />
                  Start scanning immediately when setup finishes
                </label>
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 8, flexWrap: 'wrap', gap: 8 }}>
              <button type="button" className="btn" onClick={() => { setStepError(''); setStep(1); }}>
                <ArrowLeft size={15} /> Back
              </button>
              <button type="button" className="btn btn-primary" onClick={() => { setStepError(''); setStep(3); }}>
                {addedLibs.length > 0 ? 'Next: AI & Models' : 'Skip for Now'} <ArrowRight size={15} />
              </button>
            </div>
          </div>
        )}

        {/* Step 3: AI & Models (Optional) */}
        {step === 3 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ fontSize: 13, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
              Optionally connect <strong>Ollama</strong> or <strong>LM Studio</strong> on this computer or another machine on your LAN for smart descriptions and semantic search. Browsing and keyword search always work without AI.
            </div>

            <form onSubmit={handleAddAiHost} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 8 }}>
                {AI_PROVIDER_PRESETS.map((preset) => {
                  const active = aiProvider === preset.key;
                  return (
                    <button
                      key={preset.key}
                      type="button"
                      onClick={() => handleSelectAiProvider(preset.key)}
                      style={{
                        textAlign: 'left',
                        padding: '10px 12px',
                        borderRadius: 'var(--radius-sm)',
                        border: `1px solid ${active ? 'var(--accent)' : 'var(--border-subtle)'}`,
                        background: active ? 'var(--accent-soft)' : 'var(--bg-input)',
                        color: 'var(--text-primary)',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, fontWeight: 600, marginBottom: 2 }}>
                        <Cpu size={14} color={active ? 'var(--accent)' : 'var(--text-secondary)'} /> {preset.label}
                      </div>
                      <div style={{ fontSize: 11.5, color: 'var(--text-muted)', lineHeight: 1.3 }}>{preset.desc}</div>
                    </button>
                  );
                })}
              </div>

              <div className="field">
                <label htmlFor="setup-ai-url">Server URL</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input
                    id="setup-ai-url"
                    className="input mono"
                    style={{ flex: 1, minWidth: 0 }}
                    placeholder={aiProvider === 'ollama' ? 'http://127.0.0.1:11434' : 'http://127.0.0.1:1234'}
                    value={aiUrl}
                    onChange={(e) => {
                      setAiUrl(e.target.value);
                      setAiProbeResult(null);
                      setAiProbeError('');
                    }}
                  />
                  <button
                    type="button"
                    className="btn"
                    style={{ flexShrink: 0 }}
                    disabled={aiProbeBusy || !aiUrl.trim()}
                    onClick={handleTestAiEndpoint}
                  >
                    {aiProbeBusy ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />} Test &amp; Find Models
                  </button>
                </div>
                {aiProbeResult?.reachable && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: '#6ee7b7', marginTop: 4 }}>
                    <Check size={12} /> Connected · {aiModels.length} model{aiModels.length === 1 ? '' : 's'} found
                  </div>
                )}
                {aiProbeError && (
                  <div style={{ fontSize: 12, color: '#fda4af', marginTop: 4 }}>{aiProbeError}</div>
                )}
              </div>

              <div className="field">
                <label htmlFor="setup-ai-name">Server Name</label>
                <input
                  id="setup-ai-name"
                  className="input"
                  placeholder="e.g. Local Ollama, Mac Studio"
                  value={aiName}
                  onChange={(e) => {
                    setAiNameTouched(true);
                    setAiName(e.target.value);
                  }}
                />
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
                <div className="field">
                  <label htmlFor="setup-ai-embed">Embedding Model (optional)</label>
                  <input
                    id="setup-ai-embed"
                    list="setup-ai-models-list"
                    className="input mono"
                    placeholder="e.g. nomic-embed-text"
                    value={aiEmbedModel}
                    onChange={(e) => setAiEmbedModel(e.target.value)}
                  />
                  {aiModels.length > 0 && (
                    <select
                      className="select"
                      aria-label="Pick discovered embedding model"
                      style={{ marginTop: 6 }}
                      value={aiModels.includes(aiEmbedModel) ? aiEmbedModel : ''}
                      onChange={(e) => { if (e.target.value) setAiEmbedModel(e.target.value); }}
                    >
                      <option value="">Pick discovered model…</option>
                      {aiModels.map((m) => (
                        <option key={m} value={m}>{m}</option>
                      ))}
                    </select>
                  )}
                </div>
                <div className="field">
                  <label htmlFor="setup-ai-vision">Vision Model (optional)</label>
                  <input
                    id="setup-ai-vision"
                    list="setup-ai-models-list"
                    className="input mono"
                    placeholder="e.g. llama3.2-vision"
                    value={aiVisionModel}
                    onChange={(e) => setAiVisionModel(e.target.value)}
                  />
                  {aiModels.length > 0 && (
                    <select
                      className="select"
                      aria-label="Pick discovered vision model"
                      style={{ marginTop: 6 }}
                      value={aiModels.includes(aiVisionModel) ? aiVisionModel : ''}
                      onChange={(e) => { if (e.target.value) setAiVisionModel(e.target.value); }}
                    >
                      <option value="">Pick discovered model…</option>
                      {aiModels.map((m) => (
                        <option key={m} value={m}>{m}</option>
                      ))}
                    </select>
                  )}
                </div>
              </div>

              <datalist id="setup-ai-models-list">
                {aiModels.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>

              <button type="submit" className="btn" disabled={aiSaveBusy || !aiUrl.trim()} style={{ alignSelf: 'flex-start' }}>
                {aiSaveBusy ? <Loader2 size={14} className="spin" /> : <Plus size={14} />} Add AI Server
              </button>
            </form>

            {aiHosts.length > 0 && (
              <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--text-secondary)' }}>
                  Connected AI Servers ({aiHosts.length})
                </div>
                {aiHosts.map((host) => (
                  <div
                    key={host.id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      padding: '8px 11px',
                      borderRadius: 'var(--radius-sm)',
                      border: '1px solid var(--border-subtle)',
                      background: 'var(--bg-input)',
                    }}
                  >
                    <div style={{ minWidth: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
                      <Server size={14} color="var(--accent)" style={{ flexShrink: 0 }} />
                      <div style={{ minWidth: 0 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                          <span style={{ fontSize: 13, fontWeight: 600 }}>{host.name}</span>
                          <span className="badge badge-neutral">{formatAiProvider(host.provider)}</span>
                        </div>
                        <div className="mono" style={{ fontSize: 11.5, color: 'var(--text-muted)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {host.endpoint_url}
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      onClick={() => handleRemoveAiHost(host)}
                      title="Remove AI server"
                      style={{ flexShrink: 0 }}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                ))}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 8, flexWrap: 'wrap', gap: 8 }}>
              <button type="button" className="btn" onClick={() => { setStepError(''); setStep(2); }}>
                <ArrowLeft size={15} /> Back
              </button>
              <button type="button" className="btn btn-primary" onClick={() => { setStepError(''); setStep(4); }}>
                {aiHosts.length > 0 ? 'Next: Finish' : 'Skip for Now'} <ArrowRight size={15} />
              </button>
            </div>
          </div>
        )}

        {/* Step 4: Finish */}
        {step === 4 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div
              style={{
                border: '1px solid var(--border-subtle)',
                borderRadius: 'var(--radius-md)',
                background: 'var(--bg-input)',
                padding: 14,
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
                fontSize: 13,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
                <span style={{ color: 'var(--text-secondary)' }}>Access mode</span>
                <strong>{requireLogin ? 'Require Sign-In' : 'Open Access (No Login)'}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
                <span style={{ color: 'var(--text-secondary)' }}>Local network (LAN)</span>
                <strong>{exposeToLan ? `Shared on port ${portValid ? parsedPort : portInput}` : 'This computer only'}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
                <span style={{ color: 'var(--text-secondary)' }}>Libraries connected</span>
                <strong>{addedLibs.length}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
                <span style={{ color: 'var(--text-secondary)' }}>AI servers connected</span>
                <strong>{aiHosts.length}</strong>
              </div>
              {addedLibs.length > 0 && (
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
                  <span style={{ color: 'var(--text-secondary)' }}>Initial scan</span>
                  <strong>{startScanOnFinish ? 'Starts automatically' : 'Manual later'}</strong>
                </div>
              )}
            </div>

            <label
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 10,
                padding: 12,
                borderRadius: 'var(--radius-sm)',
                border: '1px solid var(--border-subtle)',
                background: 'var(--bg-input)',
                cursor: 'pointer',
              }}
            >
              <input
                type="checkbox"
                checked={enrichEnabled}
                onChange={(e) => setEnrichEnabled(e.target.checked)}
                style={{ marginTop: 2 }}
              />
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, fontWeight: 600 }}>
                  <Sparkles size={14} color="var(--accent)" /> Auto-fetch public Unreal store info
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 2 }}>
                  Applies only to Unreal packs with store links. Personal photos and mixed folders are never looked up online.
                </div>
              </div>
            </label>

            <div style={{ fontSize: 12, color: 'var(--text-muted)', textAlign: 'center' }}>
              Your original files are never moved, renamed, or modified. You can change any of these settings later in Admin.
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4, flexWrap: 'wrap', gap: 8 }}>
              <button type="button" className="btn" disabled={finishBusy} onClick={() => { setStepError(''); setStep(3); }}>
                <ArrowLeft size={15} /> Back
              </button>
              <button type="button" className="btn btn-primary" disabled={finishBusy} onClick={() => handleFinish(false)}>
                {finishBusy ? <Loader2 size={15} className="spin" /> : <Check size={15} />} Finish &amp; Open Library
              </button>
            </div>
          </div>
        )}
      </div>

      <FolderBrowserModal
        open={browseOpen}
        initialPath={folderPath}
        onClose={() => setBrowseOpen(false)}
        onSelect={handleSelectFolder}
      />
    </div>
  );
};
