import React, { useCallback, useEffect, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronUp,
  Cpu,
  Loader2,
  Pause,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Server,
  Sparkles,
  Trash2,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { AiModelAssignments, AiModelFields, formatAiOperation, getConfiguredAiModels, isAiModelOperation } from './AiModelFields';
import { ConfirmDialog, Modal } from './Modal';

export type AiProviderKey = 'ollama' | 'lm_studio';

export interface AiProviderPreset {
  key: AiProviderKey;
  label: string;
  defaultUrl: string;
  defaultName: string;
  desc: string;
}

export const AI_PROVIDER_PRESETS: AiProviderPreset[] = [
  {
    key: 'ollama',
    label: 'Ollama',
    defaultUrl: 'http://127.0.0.1:11434',
    defaultName: 'Local Ollama',
    desc: 'Great for local PCs, Linux servers, and Macs on your LAN',
  },
  {
    key: 'lm_studio',
    label: 'LM Studio',
    defaultUrl: 'http://127.0.0.1:1234',
    defaultName: 'Local LM Studio',
    desc: 'Easy desktop app with OpenAI-compatible local server',
  },
];

export interface AiProbeModel {
  name: string;
  digest?: string;
}

type AiModelCapability = { supported: boolean; model?: string; dimensions?: number; error?: string };

export interface AiProbeResponse {
  reachable: boolean;
  provider: string;
  models?: AiProbeModel[];
  capabilities?: Record<string, AiModelCapability>;
  error?: string;
}

export interface AiHostRecord {
  id: string;
  name: string;
  provider: string;
  endpoint_url: string;
  enabled: boolean;
  paused: boolean;
  enabled_operations: string[];
  models: Record<string, string>;
  schedule_mode: 'immediate' | 'scheduled' | 'manual';
  window_timezone: string;
  window_start_hour: number;
  window_end_hour: number;
  max_active_jobs: number;
  timeout_seconds: number;
  last_probe: AiProbeResponse | null;
  last_probe_at?: string | null;
  capabilities?: Record<string, AiModelCapability>;
  consecutive_failures?: number;
  last_error: string | null;
}

interface AiCoverageItem {
  library_id: string;
  library_name: string;
  processing_mode: 'off' | 'manual' | 'automatic';
  allow_inference: boolean;
  allow_unreviewed_retrieval: boolean;
  allow_query_embedding: boolean;
  policy_revision: number;
  input_scope: { metadata: boolean; derivatives: boolean; team_notes: boolean; private_notes: boolean; originals: boolean };
  total_assets: number;
  text_vector_assets: number;
  image_vector_assets: number;
  observed_assets: number;
  pending_suggestions: number;
  queued_jobs: number;
  failed_jobs: number;
}

interface AiFailedJob {
  id: string;
  host_name: string;
  asset_title: string;
  operation: string;
  model: string;
  attempts: number;
  max_retries: number;
  last_error: string | null;
  updated_at: string;
}

interface AiPayloadPreview {
  library_id: string;
  sample_asset_id: string | null;
  input_scope: Record<string, boolean>;
  text_payload_example: Record<string, unknown>;
  excluded_fields: string[];
}

interface AiStatusSummary {
  host_count: number;
  enabled_hosts: number;
  jobs: Record<string, number>;
  active_vectors: Record<string, number>;
  pending_suggestions: number;
}

interface LibraryOption {
  id: string;
  name: string;
}

export function formatAiProvider(provider: string): string {
  if (provider === 'lm_studio') return 'LM Studio';
  if (provider === 'ollama') return 'Ollama';
  return provider;
}

function getHostStatusBadge(host: AiHostRecord): { label: string; className: string } {
  if (!host.enabled || host.paused) return { label: 'Paused', className: 'badge-neutral' };
  if (host.last_probe?.reachable === true) return { label: 'Online', className: 'badge-success' };
  if (host.last_error || host.last_probe?.reachable === false) return { label: 'Offline', className: 'badge-danger' };
  return { label: 'Untested', className: 'badge-neutral' };
}

function formatScheduleSummary(host: AiHostRecord): string {
  if (host.schedule_mode === 'manual') return 'Manual only';
  if (host.schedule_mode === 'scheduled') {
    const start = String(host.window_start_hour).padStart(2, '0');
    const end = String(host.window_end_hour).padStart(2, '0');
    return `Scheduled ${start}:00–${end}:00 ${host.window_timezone || 'UTC'}`;
  }
  return 'Immediate';
}

function formatModelTestError(error?: string): string {
  if (error?.includes('ReadTimeout')) return 'The model server took too long to respond. Try a longer request timeout.';
  const rejected = error?.match(/^unsupported_modality_or_model \((\d+)\)$/);
  if (rejected) return `The model server rejected this operation (HTTP ${rejected[1]}). Check the model assignment.`;
  return error || 'The test returned no usable result.';
}

export const AiHostsPanel: React.FC = () => {
  const { notify } = useAuth();
  const [hosts, setHosts] = useState<AiHostRecord[]>([]);
  const [status, setStatus] = useState<AiStatusSummary | null>(null);
  const [coverage, setCoverage] = useState<AiCoverageItem[]>([]);
  const [failedJobs, setFailedJobs] = useState<AiFailedJob[]>([]);
  const [payloadPreview, setPayloadPreview] = useState<AiPayloadPreview | null>(null);
  const [policyBusyLib, setPolicyBusyLib] = useState<string | null>(null);
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null);
  const [libraries, setLibraries] = useState<LibraryOption[]>([]);
  const [selectedLibId, setSelectedLibId] = useState('');
  const [enqueueBusy, setEnqueueBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busyHostId, setBusyHostId] = useState<string | null>(null);
  const [removeTarget, setRemoveTarget] = useState<AiHostRecord | null>(null);
  const [editTarget, setEditTarget] = useState<AiHostRecord | null>(null);
  const [editAssignments, setEditAssignments] = useState<AiModelAssignments>({});
  const [editTimeout, setEditTimeout] = useState('');
  const [editBusy, setEditBusy] = useState(false);
  const editModels = getConfiguredAiModels(editAssignments);
  const editOperations = Object.keys(editModels);

  // Add server form state
  const [provider, setProvider] = useState<AiProviderKey>('ollama');
  const [serverName, setServerName] = useState('Local Ollama');
  const [nameTouched, setNameTouched] = useState(false);
  const [endpointUrl, setEndpointUrl] = useState('http://127.0.0.1:11434');
  const [probeBusy, setProbeBusy] = useState(false);
  const [probeResult, setProbeResult] = useState<AiProbeResponse | null>(null);
  const [probeError, setProbeError] = useState('');
  const [discoveredModels, setDiscoveredModels] = useState<string[]>([]);

  const [modelAssignments, setModelAssignments] = useState<AiModelAssignments>({});
  const configuredModels = getConfiguredAiModels(modelAssignments);
  const enabledOperations = Object.keys(configuredModels);
  const [showProcessingSettings, setShowProcessingSettings] = useState(false);
  const [scheduleMode, setScheduleMode] = useState<'immediate' | 'scheduled' | 'manual'>('immediate');
  const [windowStart, setWindowStart] = useState(0);
  const [windowEnd, setWindowEnd] = useState(24);
  const [maxActiveJobs, setMaxActiveJobs] = useState(1);
  const [timeoutSeconds, setTimeoutSeconds] = useState(30);
  const [saveBusy, setSaveBusy] = useState(false);

  const loadAll = useCallback(async () => {
    try {
      const [hRes, sRes, lRes, cRes, jRes] = await Promise.all([
        api<{ items: AiHostRecord[] }>('/api/ai/hosts'),
        api<AiStatusSummary>('/api/ai/status'),
        api<{ items: LibraryOption[] }>('/api/libraries'),
        api<{ items: AiCoverageItem[] }>('/api/ai/coverage').catch(() => ({ items: [] })),
        api<{ items: AiFailedJob[] }>('/api/ai/jobs?status=failed&limit=25').catch(() => ({ items: [] })),
      ]);
      setHosts(hRes.items || []);
      setStatus(sRes);
      setCoverage(cRes.items || []);
      setFailedJobs(jRes.items || []);
      const libs = lRes.items || [];
      setLibraries(libs);
      setSelectedLibId((prev) => (prev && libs.some((l) => l.id === prev) ? prev : libs[0]?.id || ''));
    } catch (err: any) {
      notify(err.message || 'Failed loading AI settings', 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  const handleUpdateLibraryPolicy = async (
    libId: string,
    patch: {
      processing_mode?: 'off' | 'manual' | 'automatic';
      allow_unreviewed_retrieval?: boolean;
      allow_query_embedding?: boolean;
      input_scope?: Record<string, boolean>;
    }
  ) => {
    setPolicyBusyLib(libId);
    try {
      await api(`/api/ai/libraries/${libId}/policy`, {
        method: 'PATCH',
        body: JSON.stringify(patch),
      });
      notify('Updated library AI policy', 'success');
      await loadAll();
    } catch (err: any) {
      notify(err.message || 'Failed updating library AI policy', 'error');
    } finally {
      setPolicyBusyLib(null);
    }
  };

  const handlePreviewPayload = async (libId: string) => {
    try {
      const res = await api<AiPayloadPreview>(`/api/ai/libraries/${libId}/payload-preview`);
      setPayloadPreview(res);
    } catch (err: any) {
      notify(err.message || 'Failed loading payload preview', 'error');
    }
  };

  const handleRetryJob = async (jobId: string) => {
    setRetryingJobId(jobId);
    try {
      await api(`/api/ai/jobs/${jobId}/retry`, { method: 'POST' });
      notify('Re-queued failed AI job', 'success');
      await loadAll();
    } catch (err: any) {
      notify(err.message || 'Failed retrying AI job', 'error');
    } finally {
      setRetryingJobId(null);
    }
  };

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const selectProvider = (next: AiProviderKey) => {
    const preset = AI_PROVIDER_PRESETS.find((p) => p.key === next);
    if (!preset) return;
    setProvider(next);
    setEndpointUrl(preset.defaultUrl);
    if (!nameTouched) setServerName(preset.defaultName);
    setProbeResult(null);
    setProbeError('');
    setDiscoveredModels([]);
  };

  const handleTestEndpoint = async () => {
    const trimmed = endpointUrl.trim();
    if (!trimmed) {
      setProbeError('Enter a server URL first.');
      return;
    }
    setProbeBusy(true);
    setProbeError('');
    setProbeResult(null);
    setDiscoveredModels([]);
    try {
      const res = await api<AiProbeResponse>('/api/ai/probe', {
        method: 'POST',
        body: JSON.stringify({ provider, endpoint_url: trimmed, timeout_seconds: 10 }),
      });
      setProbeResult(res);
      const names = (res.models || []).map((m) => m.name).filter(Boolean);
      setDiscoveredModels(names);
      if (res.reachable) {
        notify(`Connected! Found ${names.length} model${names.length === 1 ? '' : 's'}.`, 'success');
      } else {
        setProbeError(res.error || 'Could not reach server. Make sure it is running and reachable on your LAN.');
      }
    } catch (err: any) {
      setProbeError(err.message || 'Could not test server URL.');
    } finally {
      setProbeBusy(false);
    }
  };

  const handleSaveHost = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedName = serverName.trim();
    const trimmedUrl = endpointUrl.trim();
    if (trimmedName.length < 2) {
      notify('Enter a server name (at least 2 characters).', 'error');
      return;
    }
    if (!trimmedUrl) {
      notify('Enter a server URL.', 'error');
      return;
    }
    if (enabledOperations.length === 0) {
      notify('Choose or enter at least one model.', 'error');
      return;
    }
    setSaveBusy(true);
    try {
      await api<AiHostRecord>('/api/ai/hosts', {
        method: 'POST',
        body: JSON.stringify({
          name: trimmedName,
          provider,
          endpoint_url: trimmedUrl,
          enabled: true,
          paused: false,
          enabled_operations: enabledOperations,
          models: configuredModels,
          schedule_mode: scheduleMode,
          window_timezone: 'UTC',
          window_start_hour: windowStart,
          window_end_hour: windowEnd,
          max_active_jobs: maxActiveJobs,
          timeout_seconds: timeoutSeconds,
        }),
      });
      notify(`Added AI server "${trimmedName}"`, 'success');
      setModelAssignments({});
      setNameTouched(false);
      setProbeResult(null);
      setProbeError('');
      setDiscoveredModels([]);
      const preset = AI_PROVIDER_PRESETS.find((p) => p.key === provider);
      if (preset) setServerName(preset.defaultName);
      await loadAll();
    } catch (err: any) {
      notify(err.message || 'Failed adding AI server', 'error');
    } finally {
      setSaveBusy(false);
    }
  };

  const handleHostAction = async (host: AiHostRecord, action: 'probe' | 'pause' | 'resume' | 'dispatch') => {
    setBusyHostId(host.id);
    try {
      if (action === 'probe') {
        const res = await api<AiProbeResponse>(`/api/ai/hosts/${host.id}/probe`, { method: 'POST' });
        if (!res.reachable) {
          notify(`"${host.name}" is offline: ${res.error || 'Unreachable'}`, 'error');
        } else if (Object.values(res.capabilities ?? {}).some((capability) => !capability.supported)) {
          notify(`"${host.name}" is online. Check the failed model tests on the server card.`, 'error');
        } else {
          notify(`"${host.name}" is online.`, 'success');
        }
      } else if (action === 'pause') {
        await api(`/api/ai/hosts/${host.id}/pause`, { method: 'POST' });
        notify(`Paused "${host.name}"`, 'info');
      } else if (action === 'resume') {
        await api(`/api/ai/hosts/${host.id}/resume`, { method: 'POST' });
        notify(`Resumed "${host.name}"`, 'success');
      } else if (action === 'dispatch') {
        const res = await api<{
          dispatched?: number;
          completed?: number;
          processed?: number;
          succeeded?: number;
          failed?: number;
        }>(
          `/api/ai/hosts/${host.id}/dispatch?manual=true`,
          { method: 'POST' }
        );
        const processed = res.completed ?? res.dispatched ?? res.processed ?? 0;
        notify(
          processed > 0
            ? `Processed ${processed} queued job${processed === 1 ? '' : 's'} on "${host.name}"`
            : `No queued jobs ready for "${host.name}"`,
          'info'
        );
      }
      await loadAll();
    } catch (err: any) {
      notify(err.message || `Action failed for "${host.name}"`, 'error');
    } finally {
      setBusyHostId(null);
    }
  };

  const openModelEditor = (host: AiHostRecord) => {
    const assignments: AiModelAssignments = {};
    for (const operation of host.enabled_operations) {
      if (isAiModelOperation(operation)) assignments[operation] = host.models[operation];
    }
    setEditTarget(host);
    setEditAssignments(assignments);
    setEditTimeout(String(host.timeout_seconds));
  };

  const handleSaveModelEdits = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTarget || editBusy) return;
    const timeout = Number(editTimeout);
    const otherOperations = editTarget.enabled_operations.filter((operation) => !isAiModelOperation(operation));
    if (editOperations.length === 0 && otherOperations.length === 0) {
      notify('Choose or enter at least one model.', 'error');
      return;
    }
    if (!Number.isFinite(timeout) || timeout < 1 || timeout > 300) {
      notify('Enter a request timeout between 1 and 300 seconds.', 'error');
      return;
    }
    const otherModels = Object.fromEntries(Object.entries(editTarget.models).filter(([operation]) => !isAiModelOperation(operation)));
    setEditBusy(true);
    try {
      await api(`/api/ai/hosts/${editTarget.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          models: { ...otherModels, ...editModels },
          enabled_operations: [...otherOperations, ...editOperations],
          timeout_seconds: timeout,
        }),
      });
      setEditTarget(null);
      notify(`Saved model settings for "${editTarget.name}"`, 'success');
      await loadAll();
    } catch (err: any) {
      notify(err.message || 'Failed updating model settings', 'error');
    } finally {
      setEditBusy(false);
    }
  };

  const handleEnqueueLibrary = async () => {
    if (!selectedLibId) return;
    setEnqueueBusy(true);
    try {
      const res = await api<{ enqueued?: number; queued?: number; skipped_reason?: string }>(
        `/api/ai/libraries/${selectedLibId}/enqueue`,
        {
          method: 'POST',
          body: JSON.stringify({}),
        }
      );
      const queued = res.enqueued ?? res.queued ?? 0;
      notify(
        queued > 0
          ? `Queued ${queued} AI analysis job${queued === 1 ? '' : 's'}`
          : res.skipped_reason === 'inference_disabled_for_library'
            ? 'AI analysis is disabled for this library. Enable library AI opt-in first.'
            : 'No new AI jobs queued (connect a host with models assigned first)',
        queued > 0 ? 'success' : 'info'
      );
      await loadAll();
    } catch (err: any) {
      notify(err.message || 'Failed queuing AI analysis', 'error');
    } finally {
      setEnqueueBusy(false);
    }
  };

  const activeVectorCount = Object.values(status?.active_vectors || {}).reduce((a, b) => a + b, 0);
  const queuedOrRunning = (status?.jobs?.queued || 0) + (status?.jobs?.running || 0);
  const completedJobs = status?.jobs?.completed || 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* Status Strip */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">AI Servers</div>
          <div className="kpi-value">{status?.enabled_hosts ?? 0}</div>
          <div className="kpi-sub">{status?.host_count ?? 0} configured</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Queued / Running</div>
          <div className="kpi-value">{queuedOrRunning.toLocaleString()}</div>
          <div className="kpi-sub">{completedJobs.toLocaleString()} completed</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Indexed Vectors</div>
          <div className="kpi-value">{activeVectorCount.toLocaleString()}</div>
          <div className="kpi-sub">Semantic &amp; visual search</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Pending Suggestions</div>
          <div className="kpi-value">{(status?.pending_suggestions ?? 0).toLocaleString()}</div>
          <div className="kpi-sub">Review in Issue Center</div>
        </div>
      </div>

      {/* Per-Library Consent, Mode & Coverage */}
      {coverage.length > 0 && (
        <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div>
            <h2 style={{ margin: 0, fontSize: 16 }}>Library Processing Policy &amp; Coverage</h2>
            <p style={{ margin: '4px 0 0', fontSize: 12.5, color: 'var(--text-secondary)' }}>
              Choose <strong>Manual</strong> to queue analysis yourself or <strong>Automatic</strong> to let Depot queue it for eligible assets in the library.
            </p>
            <p style={{ margin: '4px 0 0', fontSize: 12.5, color: 'var(--text-secondary)' }}>
              Private notes, root paths, and original library media stay out of AI requests.
            </p>
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--border-subtle)', textAlign: 'left', color: 'var(--text-muted)' }}>
                  <th style={{ padding: '6px 8px' }}>Library</th>
                  <th style={{ padding: '6px 8px' }}>Mode</th>
                  <th style={{ padding: '6px 8px' }}>Input Scope</th>
                  <th style={{ padding: '6px 8px' }}>Coverage</th>
                  <th style={{ padding: '6px 8px' }}>Queue</th>
                  <th style={{ padding: '6px 8px' }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {coverage.map((c) => {
                  const busy = policyBusyLib === c.library_id;
                  return (
                    <tr key={c.library_id} style={{ borderBottom: '1px solid var(--border-subtle)' }}>
                      <td style={{ padding: '8px', fontWeight: 600 }}>{c.library_name}</td>
                      <td style={{ padding: '8px' }}>
                        <select
                          className="select"
                          aria-label={`Processing mode for ${c.library_name}`}
                          value={c.processing_mode}
                          disabled={busy}
                          onChange={(e) =>
                            handleUpdateLibraryPolicy(c.library_id, {
                              processing_mode: e.target.value as 'off' | 'manual' | 'automatic',
                              allow_query_embedding: c.allow_query_embedding && e.target.value !== 'off',
                            })
                          }
                        >
                          <option value="off">Off</option>
                          <option value="manual">Manual</option>
                          <option value="automatic">Automatic</option>
                        </select>
                      </td>
                      <td style={{ padding: '8px' }}>
                        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                            <input
                              type="checkbox"
                              checked={c.allow_query_embedding}
                              disabled={busy || !c.allow_inference}
                              onChange={(e) =>
                                handleUpdateLibraryPolicy(c.library_id, { allow_query_embedding: e.target.checked })
                              }
                            />
                            Send search terms to model
                          </label>
                          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                            <input
                              type="checkbox"
                              checked={Boolean(c.input_scope?.team_notes)}
                              disabled={busy}
                              onChange={(e) =>
                                handleUpdateLibraryPolicy(c.library_id, {
                                  input_scope: { ...c.input_scope, team_notes: e.target.checked },
                                })
                              }
                            />
                            Team notes
                          </label>
                          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                            <input
                              type="checkbox"
                              checked={c.allow_unreviewed_retrieval}
                              disabled={busy || !c.allow_inference}
                              onChange={(e) =>
                                handleUpdateLibraryPolicy(c.library_id, {
                                  allow_unreviewed_retrieval: e.target.checked,
                                })
                              }
                            />
                            Unreviewed search
                          </label>
                        </div>
                      </td>
                      <td style={{ padding: '8px', whiteSpace: 'nowrap' }}>
                        <div>Text search {c.text_vector_assets}/{c.total_assets}</div>
                        <div>Visual search {c.image_vector_assets}/{c.total_assets}</div>
                        <div>Vision analysis {c.observed_assets}/{c.total_assets}</div>
                      </td>
                      <td style={{ padding: '8px' }} className="mono">
                        {c.queued_jobs} queued{c.failed_jobs > 0 ? ` · ${c.failed_jobs} failed` : ''}
                      </td>
                      <td style={{ padding: '8px' }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => handlePreviewPayload(c.library_id)}
                        >
                          Preview Payload
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {payloadPreview && (
            <div style={{ padding: 12, borderRadius: 'var(--radius-sm)', background: 'var(--bg-input)', border: '1px solid var(--border-subtle)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                <strong style={{ fontSize: 12.5 }}>Outbound-Safe Payload Example (never sent automatically)</strong>
                <button type="button" className="btn btn-sm" onClick={() => setPayloadPreview(null)}>Close</button>
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 6 }}>
                Excluded fields: <span className="mono">{payloadPreview.excluded_fields.join(', ')}</span>
              </div>
              <pre className="mono" style={{ margin: 0, fontSize: 11.5, whiteSpace: 'pre-wrap', overflowX: 'auto' }}>
                {JSON.stringify(payloadPreview.text_payload_example, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      {/* Failed Jobs Explicit Retry */}
      {failedJobs.length > 0 && (
        <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <h2 style={{ margin: 0, fontSize: 16 }}>Failed AI Jobs ({failedJobs.length})</h2>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {failedJobs.map((j) => (
              <div
                key={j.id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 10,
                  padding: '8px 10px',
                  borderRadius: 'var(--radius-sm)',
                  border: '1px solid var(--border-subtle)',
                  background: 'var(--bg-input)',
                  flexWrap: 'wrap',
                }}
              >
                <div style={{ minWidth: 0, flex: '1 1 260px' }}>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>
                    {j.asset_title} <span className="badge badge-neutral">{j.operation}</span>
                  </div>
                  <div style={{ fontSize: 12, color: '#fda4af' }}>
                    {j.host_name} ({j.model}) · attempts {j.attempts}/{j.max_retries}: {j.last_error || 'Failed'}
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={retryingJobId === j.id}
                  onClick={() => handleRetryJob(j.id)}
                >
                  {retryingJobId === j.id ? <Loader2 size={12} className="spin" /> : <RefreshCw size={12} />} Retry
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Run AI Indexing Bar */}
      <div
        className="panel"
        style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}
      >
        <div style={{ flex: '1 1 260px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontWeight: 600, fontSize: 14.5 }}>
            <Sparkles size={15} color="var(--accent)" /> Analyze a Library
          </div>
          <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', marginTop: 3 }}>
            Queue the configured AI tasks for eligible assets in a library. Keyword search and browsing work even when AI servers are offline.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <select
            className="select"
            aria-label="Library to analyze"
            value={selectedLibId}
            onChange={(e) => setSelectedLibId(e.target.value)}
            disabled={libraries.length === 0 || enqueueBusy}
          >
            {libraries.length === 0 && <option value="">No libraries yet</option>}
            {libraries.map((lib) => (
              <option key={lib.id} value={lib.id}>{lib.name}</option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={!selectedLibId || enqueueBusy || hosts.length === 0}
            onClick={handleEnqueueLibrary}
          >
            {enqueueBusy ? <Loader2 size={13} className="spin" /> : <Zap size={13} />} Queue AI Analysis
          </button>
        </div>
      </div>

      {/* Connected AI Servers */}
      <div className="panel" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Server size={16} color="var(--accent)" />
            <h2 style={{ margin: 0, fontSize: 16 }}>Connected AI Servers</h2>
          </div>
          <button type="button" className="btn btn-sm" onClick={loadAll}>
            <RefreshCw size={12} /> Refresh
          </button>
        </div>

        {loading ? (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '12px 0' }}>Loading servers…</div>
        ) : hosts.length === 0 ? (
          <div style={{ fontSize: 13, color: 'var(--text-secondary)', padding: '10px 0' }}>
            Add an Ollama or LM Studio server below to set up search by meaning, visual search, or metadata suggestions.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {hosts.map((host) => {
              const badge = getHostStatusBadge(host);
              const isBusy = busyHostId === host.id;
              const modelEntries = Object.entries(host.models || {}).filter(([, val]) => Boolean(val));
              const failedTests = modelEntries.filter(([operation, model]) => {
                const capability = host.capabilities?.[operation];
                return capability?.model === model && !capability.supported;
              });
              return (
                <div
                  key={host.id}
                  style={{
                    padding: '12px 14px',
                    borderRadius: 'var(--radius-sm)',
                    border: '1px solid var(--border-subtle)',
                    background: 'var(--bg-input)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                    <div style={{ minWidth: 0, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 14 }}>{host.name}</strong>
                      <span className="badge badge-neutral">{formatAiProvider(host.provider)}</span>
                      <span className={`badge ${badge.className}`}>{badge.label}</span>
                      <span className="mono" style={{ fontSize: 12, color: 'var(--text-muted)', overflowWrap: 'anywhere' }}>
                        {host.endpoint_url}
                      </span>
                    </div>
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <button type="button" className="btn btn-sm" disabled={isBusy} onClick={() => openModelEditor(host)}>
                        <Pencil size={12} /> Edit Model Settings
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={isBusy}
                        onClick={() => handleHostAction(host, 'probe')}
                      >
                        {isBusy ? <Loader2 size={12} className="spin" /> : <RefreshCw size={12} />} Test Connection &amp; Models
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={isBusy}
                        onClick={() => handleHostAction(host, host.paused ? 'resume' : 'pause')}
                      >
                        {host.paused ? <Play size={12} /> : <Pause size={12} />} {host.paused ? 'Resume' : 'Pause'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={isBusy || host.paused}
                        onClick={() => handleHostAction(host, 'dispatch')}
                      >
                        <Zap size={12} /> Run Queued Jobs
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        disabled={isBusy}
                        onClick={() => setRemoveTarget(host)}
                      >
                        <Trash2 size={12} /> Remove
                      </button>
                    </div>
                  </div>

                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', fontSize: 12, color: 'var(--text-secondary)', alignItems: 'center' }}>
                    {modelEntries.length === 0 ? (
                      <span style={{ color: 'var(--text-muted)' }}>No models assigned yet</span>
                    ) : (
                      modelEntries.map(([op, modelName]) => {
                        const cap = host.capabilities?.[op];
                        return (
                          <span key={op} className="badge badge-neutral">
                            {formatAiOperation(op)}{' '}
                            <span className="mono">{modelName}</span>
                            {cap?.model === modelName && (
                              <span
                                title={cap.error || (cap.dimensions ? `${cap.dimensions} embedding dimensions` : undefined)}
                                style={{ marginLeft: 4, color: cap.supported ? '#4ade80' : '#fda4af' }}
                              >
                                {cap.supported ? 'Passed test' : 'Test failed'}
                              </span>
                            )}
                          </span>
                        );
                      })
                    )}
                    <span style={{ color: 'var(--text-muted)' }}>·</span>
                    <span>{formatScheduleSummary(host)}</span>
                    <span style={{ color: 'var(--text-muted)' }}>·</span>
                    <span>Max {host.max_active_jobs} parallel</span>
                  </div>

                  {failedTests.length > 0 && (
                    <ul style={{ margin: 0, paddingLeft: 18, color: '#fda4af', fontSize: 12 }}>
                      {failedTests.map(([operation]) => (
                        <li key={operation}>
                          <strong>{formatAiOperation(operation)}</strong> · {formatModelTestError(host.capabilities?.[operation]?.error)}
                        </li>
                      ))}
                    </ul>
                  )}

                  {host.last_error && (
                    <div style={{ fontSize: 12, color: '#fda4af' }}>
                      Last error: {host.last_error}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Add AI Server Form */}
      <form className="panel" onSubmit={handleSaveHost} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div>
          <h2 style={{ margin: '0 0 4px', fontSize: 16 }}>Add AI Server</h2>
          <div style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>
            Connect Ollama or LM Studio running on this computer or another machine on your local network (for example a Mac Studio or Windows GPU box). Public internet URLs are blocked.
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
          {AI_PROVIDER_PRESETS.map((preset) => {
            const active = provider === preset.key;
            return (
              <button
                key={preset.key}
                type="button"
                onClick={() => selectProvider(preset.key)}
                style={{
                  textAlign: 'left',
                  padding: '12px 13px',
                  borderRadius: 'var(--radius-sm)',
                  border: `1px solid ${active ? 'var(--accent)' : 'var(--border-subtle)'}`,
                  background: active ? 'var(--accent-soft)' : 'var(--bg-input)',
                  color: 'var(--text-primary)',
                  cursor: 'pointer',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontWeight: 600, fontSize: 13.5, marginBottom: 3 }}>
                  <Cpu size={14} color={active ? 'var(--accent)' : 'var(--text-secondary)'} /> {preset.label}
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.35 }}>{preset.desc}</div>
              </button>
            );
          })}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
          <div className="field">
            <label htmlFor="ai-server-name">Server Name</label>
            <input
              id="ai-server-name"
              className="input"
              placeholder="e.g. Studio Mac, GPU PC"
              value={serverName}
              onChange={(e) => {
                setNameTouched(true);
                setServerName(e.target.value);
              }}
            />
          </div>
          <div className="field">
            <label htmlFor="ai-server-url">Server URL</label>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                id="ai-server-url"
                className="input mono"
                style={{ flex: 1, minWidth: 0 }}
                placeholder={provider === 'ollama' ? 'http://192.168.1.50:11434' : 'http://192.168.1.50:1234'}
                value={endpointUrl}
                onChange={(e) => {
                  setEndpointUrl(e.target.value);
                  setProbeResult(null);
                  setProbeError('');
                  setDiscoveredModels([]);
                }}
              />
              <button
                type="button"
                className="btn"
                style={{ flexShrink: 0 }}
                disabled={probeBusy || !endpointUrl.trim()}
                onClick={handleTestEndpoint}
              >
                {probeBusy ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />} Test &amp; Find Models
              </button>
            </div>
          </div>
        </div>

        {probeResult?.reachable && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: '#6ee7b7' }}>
            <Check size={14} /> Connected · {discoveredModels.length} model{discoveredModels.length === 1 ? '' : 's'} discovered
          </div>
        )}
        {probeError && (
          <div style={{ fontSize: 12.5, color: '#fda4af' }}>{probeError}</div>
        )}

        <AiModelFields
          idPrefix="ai-panel"
          assignments={modelAssignments}
          discoveredModels={discoveredModels}
          onChange={setModelAssignments}
        />

        <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 10 }}>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            aria-expanded={showProcessingSettings}
            style={{ paddingLeft: 0, color: 'var(--text-secondary)' }}
            onClick={() => setShowProcessingSettings((v) => !v)}
          >
            {showProcessingSettings ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
            Processing Settings
          </button>

          {showProcessingSettings && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12, marginTop: 12 }}>
              <div className="field">
                <label htmlFor="ai-schedule-mode">Processing Schedule</label>
                <select
                  id="ai-schedule-mode"
                  className="select"
                  value={scheduleMode}
                  onChange={(e) => setScheduleMode(e.target.value as 'immediate' | 'scheduled' | 'manual')}
                >
                  <option value="immediate">Immediate</option>
                  <option value="scheduled">Scheduled window (UTC)</option>
                  <option value="manual">Manual only</option>
                </select>
              </div>
              {scheduleMode === 'scheduled' && (
                <>
                  <div className="field">
                    <label htmlFor="ai-win-start">Start Hour (0–23)</label>
                    <input
                      id="ai-win-start"
                      type="number"
                      min={0}
                      max={23}
                      className="input mono"
                      value={windowStart}
                      onChange={(e) => setWindowStart(Number(e.target.value) || 0)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="ai-win-end">End Hour (0–24)</label>
                    <input
                      id="ai-win-end"
                      type="number"
                      min={0}
                      max={24}
                      className="input mono"
                      value={windowEnd}
                      onChange={(e) => setWindowEnd(Number(e.target.value) || 24)}
                    />
                  </div>
                </>
              )}
              <div className="field">
                <label htmlFor="ai-max-jobs">Max Parallel Jobs</label>
                <input
                  id="ai-max-jobs"
                  type="number"
                  min={1}
                  max={16}
                  className="input mono"
                  value={maxActiveJobs}
                  onChange={(e) => setMaxActiveJobs(Math.max(1, Math.min(16, Number(e.target.value) || 1)))}
                />
              </div>
              <div className="field">
                <label htmlFor="ai-timeout">Timeout (seconds)</label>
                <input
                  id="ai-timeout"
                  type="number"
                  min={1}
                  max={300}
                  className="input mono"
                  value={timeoutSeconds}
                  onChange={(e) => setTimeoutSeconds(Math.max(1, Math.min(300, Number(e.target.value) || 30)))}
                />
              </div>
            </div>
          )}
        </div>

        <div>
          <button type="submit" className="btn btn-primary" disabled={saveBusy || enabledOperations.length === 0}>
            {saveBusy ? <Loader2 size={14} className="spin" /> : <Plus size={14} />} Save AI Server
          </button>
        </div>
      </form>

      <Modal
        open={editTarget !== null}
        onClose={() => { if (!editBusy) setEditTarget(null); }}
        title={`Edit Model Settings${editTarget ? ` for ${editTarget.name}` : ''}`}
        wide
      >
        <form onSubmit={handleSaveModelEdits} style={{ display: 'grid', gap: 14 }}>
          <AiModelFields
            idPrefix="ai-edit"
            assignments={editAssignments}
            discoveredModels={editTarget?.last_probe?.models?.map((model) => model.name) ?? []}
            onChange={setEditAssignments}
          />
          <div className="field">
            <label htmlFor="ai-edit-timeout">Request Timeout (seconds)</label>
            <input
              id="ai-edit-timeout"
              type="number"
              className="input mono"
              min={1}
              max={300}
              step="any"
              required
              value={editTimeout}
              onChange={(e) => setEditTimeout(e.target.value)}
              aria-describedby="ai-edit-timeout-help"
            />
            <small id="ai-edit-timeout-help">Allow time for the server to load a model on its first request.</small>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" disabled={editBusy} onClick={() => setEditTarget(null)}>Cancel</button>
            <button type="submit" className="btn btn-primary" disabled={editBusy}>Save Model Settings</button>
          </div>
        </form>
      </Modal>

      <ConfirmDialog
        open={Boolean(removeTarget)}
        onClose={() => setRemoveTarget(null)}
        onConfirm={async () => {
          if (!removeTarget) return;
          const target = removeTarget;
          setRemoveTarget(null);
          try {
            await api(`/api/ai/hosts/${target.id}`, { method: 'DELETE' });
            notify(`Removed "${target.name}"`, 'info');
            await loadAll();
          } catch (err: any) {
            notify(err.message || 'Failed removing server', 'error');
          }
        }}
        title="Remove AI Server?"
        message={`Disconnect "${removeTarget?.name || ''}" (${removeTarget?.endpoint_url || ''}) from Depot? Existing catalog assets and manual tags are untouched.`}
        confirmLabel="Remove Server"
        danger
      />
    </div>
  );
};
