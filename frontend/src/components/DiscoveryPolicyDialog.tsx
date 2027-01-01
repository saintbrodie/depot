import { useEffect, useRef, useState } from 'react';
import { api, formatBytes } from '../api';
import { Library } from '../types';
import { Modal } from './Modal';
import { LibraryScopeEditor, FolderSelection } from './LibraryScopeEditor';

interface PolicyReview {
  obsolete_managed_exclusions: string[];
  observed_count: number;
  matched_count: number;
  new_count: number;
  existing_without_match: number;
  hidden_count: number;
  hidden_samples: string[];
  restored_count: number;
  retained_count: number;
  uncertain_count: number;
  raw_files: number | null;
  observed_bytes: number | null;
  packs: number;
  observed_versions: number;
  unknown_formats: number;
  new_samples: string[];
  existing_without_match_samples: string[];
  boundary_conflicts: number;
  boundary_conflict_samples: string[];
  coverage: { status: string; exclusions: unknown[]; gaps: {relative_path: string; reason: string}[] };
  confirmation: string | null;
}

const lines = (value: string) => value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);

type Revision = {id: number; mode: string; discovery_config: Library['discovery_config']; changed_at: string};
function policyForm(config: Library['discovery_config']) {
  const hints = Object.entries((config.subtree_hints ?? {}) as Record<string, string>);
  return {
    mode: (config.selection_mode === 'selected' ? 'selected' : 'all') as FolderSelection['selection_mode'],
    includes: (Array.isArray(config.include_paths) ? config.include_paths : []) as string[],
    exclude: (Array.isArray(config.exclude_paths) ? config.exclude_paths : []).join('\n'),
    hint: config.discovery_hint === 'unreal' ? 'unreal' : 'automatic',
    software: config.allow_software === true, runtime: config.exclude_runtime_dirs !== false,
    names: (Array.isArray(config.exclude_dir_names) ? config.exclude_dir_names : []).join('\n'),
    unrealPaths: hints.filter(([, mode]) => mode === 'unreal').map(([path]) => path).join('\n'),
    automaticPaths: hints.filter(([, mode]) => mode === 'automatic').map(([path]) => path).join('\n'),
  };
}

export default function DiscoveryPolicyDialog({ library, onClose, onApply }: {
  library: Library;
  onClose: () => void;
  onApply: () => void;
}) {
  const base = `/api/libraries/${library.id}/discovery-policy`;
  const [existing, setExisting] = useState(library.discovery_config ?? {});
  const [history, setHistory] = useState<Revision[]>([]);
  const [form, setForm] = useState(() => policyForm(existing));
  const generation = useRef(0);
  const pending = useRef<string>();
  const [review, setReview] = useState<PolicyReview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [applying, setApplying] = useState(false);
  const [progress, setProgress] = useState('');
  const [estimate, setEstimate] = useState<{catalog_items: number | null; as_of: string | null}>();
  const [restoreExact, setRestoreExact] = useState(false);
  const selector = JSON.stringify({scope_version: 2, selection_mode: form.mode, include_paths: form.includes,
    exclude_paths: lines(form.exclude), exclude_dir_names: lines(form.names), allow_software: form.software,
    exclude_runtime_dirs: form.runtime, case_sensitive: existing.case_sensitive});
  useEffect(() => {
    const controller = new AbortController();
    setEstimate(undefined);
    const timer = setTimeout(async () => {
      try {
        const result = await api<{catalog_items: number | null; as_of: string | null}>(base + '/estimate', {
          method: 'POST', signal: controller.signal, body: JSON.stringify({discovery_config: JSON.parse(selector)}),
        });
        if (!controller.signal.aborted) setEstimate(result);
      } catch { /* A partial selection has no estimate. */ }
    }, 300);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [base, selector]);
  function cancel() {
    generation.current++;
    const url = pending.current;
    pending.current = undefined;
    if (url) void api(url, { method: 'DELETE' }).catch(() => {});
    setBusy(false);
    setProgress('');
  }
  useEffect(() => {
    const controller = new AbortController();
    api<Revision[]>(base + '/history', { signal: controller.signal }).then(setHistory).catch(err => {
      if (!controller.signal.aborted) setError(err.message);
    });
    return () => { controller.abort(); cancel(); };
  }, [base]);

  const edit = (change: Partial<typeof form>) => {
    setForm(previous => ({ ...previous, ...change }));
    setRestoreExact(false);
    setReview(undefined);
    setError('');
  };
  const submit = async (apply: boolean) => {
    setBusy(true);
    setProgress(apply ? 'Revalidating the inventory…' : 'Queueing inventory review…');
    setApplying(apply);
    setError('');
    const gen = ++generation.current;
    try {
      const unreal = lines(form.unrealPaths);
      const automatic = lines(form.automaticPaths);
      if (unreal.some(path => automatic.includes(path))) throw new Error('Choose one hint per subtree.');
      const discovery_config = restoreExact ? existing : {
        ...existing,
        scope_version: 2, selection_mode: form.mode, include_paths: form.includes,
        exclude_paths: lines(form.exclude),
        allow_software: form.software, exclude_runtime_dirs: form.runtime, exclude_dir_names: lines(form.names),
        discovery_hint: form.hint,
        subtree_hints: Object.fromEntries([
          ...unreal.map(path => [path, 'unreal']),
          ...automatic.map(path => [path, 'automatic']),
        ]),
      };
      const body = JSON.stringify({ discovery_config, confirmation: apply ? review?.confirmation : undefined });
      if (apply) {
        await api(base + '/apply', { method: 'POST', body });
        onApply();
      } else {
        setReview(undefined);
        const { id } = await api<{id: string}>(base + '/reviews', { method: 'POST', body });
        const url = base + '/reviews/' + id;
        if (generation.current !== gen) { await api(url, { method: 'DELETE' }); return; }
        pending.current = url;
        while (generation.current === gen) {
          const job = await api<{ status: string; stage: string; entries: number; report: PolicyReview; error?: string }>(url);
          if (generation.current !== gen) return;
          if (job.status === 'completed') { setReview(job.report); break; }
          if (job.status === 'failed' || job.status === 'cancelled') throw new Error(job.error || 'Review cancelled.');
          setProgress(job.entries ? `${job.stage} · ${job.entries} entries inspected` : job.stage);
          await new Promise(resolve => setTimeout(resolve, 500));
        }
      }
    } catch (err) {
      if (generation.current !== gen) return;
      setReview(undefined);
      setError(err instanceof Error ? err.message : 'Could not review the discovery policy');
    } finally {
      if (generation.current === gen) { pending.current = undefined; setBusy(false); setApplying(false); }
    }
  };

  return (
    <Modal open onClose={() => { if (!applying) onClose(); }} title={`Automatic discovery policy for ${library.name}`}
      footer={
        <>
          <button type="button" className="btn" disabled={busy} onClick={() => submit(false)}>Preview inventory</button>
          {busy && !applying && <button type="button" className="btn" onClick={cancel}>Cancel review</button>}
          <button type="button" className="btn btn-primary" disabled={busy || !review?.confirmation}
            onClick={() => submit(true)}>Apply policy</button>
        </>
      }>
      <fieldset disabled={busy} style={{ display: 'grid', gap: 12, margin: 0, border: 0, padding: 0 }}>
        {history.length > 0 && <label>Previous policies <select defaultValue="" onChange={event => {
          const saved = history.find(r => r.id === Number(event.target.value));
          if (saved) { setExisting(saved.discovery_config); edit(policyForm(saved.discovery_config)); setRestoreExact(true); }
        }}><option value="">Choose a revision to review</option>
          {history.map(r => <option key={r.id} value={r.id} disabled={r.mode !== 'automatic'}>{r.changed_at} · {r.mode} · #{r.id}</option>)}
        </select></label>}
        <p>{estimate?.catalog_items != null && estimate.as_of
          ? `${estimate.catalog_items} previously visible catalog items in selection · scanned ${new Date(estimate.as_of).toLocaleString()}`
          : 'Catalog estimate unknown.'}</p>
        <LibraryScopeEditor root={library.root_path || ''} value={{ selection_mode: form.mode,
          include_paths: form.includes, exclude_paths: lines(form.exclude) }} onChange={value => edit({
            mode: value.selection_mode, includes: value.include_paths, exclude: value.exclude_paths.join('\n'),
          })} />
        <div className="field">
          <label htmlFor="policy-hint">Discovery hint</label>
          <select id="policy-hint" className="select" value={form.hint} onChange={event => edit({ hint: event.target.value })}>
            <option value="automatic">Automatic</option>
            <option value="unreal">Unreal Engine</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="policy-excluded">Excluded paths</label>
          <textarea id="policy-excluded" className="textarea mono" rows={2} placeholder="One source-relative path per line"
            value={form.exclude} onChange={event => edit({ exclude: event.target.value })} />
        </div>
        <label>
          <input type="checkbox" checked={form.software} onChange={event => edit({ software: event.target.checked })} />
          {' '}Include installers and plugins in inventory
        </label>
        <details>
          <summary>Subtree hints</summary>
          <label><input type="checkbox" checked={form.runtime} onChange={e => edit({runtime: e.target.checked})} /> Skip runtime folders</label>
          <label>Excluded folder names <textarea className="textarea" value={form.names} onChange={e => edit({names: e.target.value})} /></label>
          <div className="field">
            <label htmlFor="policy-unreal-paths">Unreal Engine paths</label>
            <textarea id="policy-unreal-paths" className="textarea mono" rows={2} placeholder="One source-relative path per line"
              value={form.unrealPaths} onChange={event => edit({ unrealPaths: event.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="policy-automatic-paths">Automatic-only paths</label>
            <textarea id="policy-automatic-paths" className="textarea mono" rows={2} placeholder="One source-relative path per line"
              value={form.automaticPaths} onChange={event => edit({ automaticPaths: event.target.value })} />
          </div>
        </details>
      </fieldset>
      {review && (
        <section aria-label="Discovery policy preview" style={{ marginTop: 16 }}>
          <p role="status">{review.observed_count} observed · {review.retained_count} retained · {review.new_count} new · {review.restored_count} restored · {review.hidden_count} hidden by policy · {review.existing_without_match} unmatched · {review.uncertain_count} uncertain</p>
          <p>Raw files: {review.raw_files ?? 'Unknown'} · Observed bytes: {review.observed_bytes == null ? 'Unknown' : formatBytes(review.observed_bytes, true)} · Packs: {review.packs} · Versions: {review.observed_versions} · Unknown formats: {review.unknown_formats}</p>
          {review.hidden_samples.length > 0 && <details><summary>Hidden by policy</summary><ul>{review.hidden_samples.map(p => <li key={p}>{p}</li>)}</ul></details>}
          {review.coverage.gaps.map(g => <p key={g.relative_path}>{g.relative_path || 'Root'} · {g.reason}</p>)}
          <p>{review.coverage.status} coverage · Excluded paths ({review.coverage.exclusions.length})</p>
          {review.new_samples.length > 0 && (
            <details><summary>New items</summary><ul>{review.new_samples.map(path => <li key={path}>{path}</li>)}</ul></details>
          )}
          {review.obsolete_managed_exclusions?.map(path => <p key={path}>
            {path} was reserved by a previous connection. Review its saved exclusion.
          </p>)}
          {review.existing_without_match_samples.length > 0 && (
            <details><summary>Existing items outside the new inventory</summary>
              <ul>{review.existing_without_match_samples.map(path => <li key={path}>{path}</li>)}</ul>
            </details>
          )}
          {review.boundary_conflicts > 0 && (
            <details>
              <summary>Overlapping package boundaries prevent this policy change</summary>
              <ul>{review.boundary_conflict_samples.map(path => <li key={path}>{path}</li>)}</ul>
            </details>
          )}
          <p>Apply saves the discovery policy. Start an index scan to refresh catalog entries.</p>
        </section>
      )}
      {busy && <p role="status">{progress}</p>}
      {error && <p role="alert">{error}</p>}
    </Modal>
  );
}
