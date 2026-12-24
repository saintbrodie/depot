import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Box,
  Camera,
  Check,
  FolderOpen,
  Globe,
  HardDrive,
  Layers,
  Loader2,
  Lock,
  Plus,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { FolderBrowserModal } from '../components/FolderBrowserModal';

interface AddedLib {
  id: string;
  name: string;
  library_type: string;
  root_path: string;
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
  const { authRequired: initialAuthReq, noLoginRole: initialNoLoginRole, markSetupComplete, refreshAuthConfig, notify } = useAuth();
  const navigate = useNavigate();

  const [step, setStep] = useState<1 | 2 | 3>(1);

  // Step 1 — Access & optional password change
  const [requireLogin, setRequireLogin] = useState(initialAuthReq);
  const [openRole, setOpenRole] = useState<'user' | 'admin'>(initialNoLoginRole);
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

  // Step 3 — Finish
  const [enrichEnabled, setEnrichEnabled] = useState(true);
  const [finishBusy, setFinishBusy] = useState(false);
  const [stepError, setStepError] = useState('');

  // Load any already-created libraries if the user revisits /setup
  useEffect(() => {
    api<{ items: AddedLib[] }>('/api/libraries')
      .then((res) => {
        if (Array.isArray(res.items) && res.items.length > 0) {
          setAddedLibs(res.items);
        }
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

  const handleFinish = async (skip = false) => {
    setStepError('');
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
      if (res.queued_scans && res.queued_scans.length > 0) {
        window.dispatchEvent(new Event('depot:jobs-changed'));
        notify(`Setup complete! Scanning ${res.queued_scans.length} librar${res.queued_scans.length === 1 ? 'y' : 'ies'}…`, 'success');
      } else {
        notify('Setup complete!', 'success');
      }
      navigate('/', { replace: true });
    } catch (err: any) {
      setStepError(err.message || 'Could not finish setup');
    } finally {
      setFinishBusy(false);
    }
  };

  return (
    <div className="login-shell" style={{ padding: '28px 16px' }}>
      <div className="login-card" style={{ maxWidth: 620, width: '100%' }}>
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
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8, marginBottom: 22 }}>
          {[
            { num: 1, label: 'Access' },
            { num: 2, label: 'Libraries' },
            { num: 3, label: 'Finish' },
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
                  gap: 6,
                  padding: '7px 10px',
                  borderRadius: 'var(--radius-sm)',
                  border: `1px solid ${active ? 'var(--accent)' : done ? 'rgba(52,211,153,0.4)' : 'var(--border-subtle)'}`,
                  background: active ? 'var(--accent-soft)' : done ? 'rgba(52,211,153,0.08)' : 'var(--bg-input)',
                  fontSize: 12.5,
                  fontWeight: active ? 600 : 500,
                  color: active ? 'var(--text-primary)' : done ? '#6ee7b7' : 'var(--text-muted)',
                }}
              >
                {done ? <Check size={13} /> : <span>{item.num}.</span>}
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

        {/* Step 1: Access & Password */}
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
              <button type="button" className="btn btn-primary" onClick={() => setStep(2)}>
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
                {addedLibs.length > 0 ? 'Next: Finish' : 'Skip for Now'} <ArrowRight size={15} />
              </button>
            </div>
          </div>
        )}

        {/* Step 3: Finish */}
        {step === 3 && (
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
                <span style={{ color: 'var(--text-secondary)' }}>Libraries connected</span>
                <strong>{addedLibs.length}</strong>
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
              Your original files are never moved, renamed, or modified. You can change any of these settings later.
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4, flexWrap: 'wrap', gap: 8 }}>
              <button type="button" className="btn" disabled={finishBusy} onClick={() => { setStepError(''); setStep(2); }}>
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
