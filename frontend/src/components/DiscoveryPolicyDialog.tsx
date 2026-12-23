import { useState } from 'react';
import { api } from '../api';
import { Library } from '../types';
import { Modal } from './Modal';

interface PolicyReview {
  observed_count: number;
  matched_count: number;
  new_count: number;
  existing_without_match: number;
  new_samples: string[];
  existing_without_match_samples: string[];
  boundary_conflicts: number;
  boundary_conflict_samples: string[];
  coverage: { status: string; exclusions: unknown[] };
  confirmation: string | null;
}

const lines = (value: string) => value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);

export default function DiscoveryPolicyDialog({ library, onClose, onApply }: {
  library: Library;
  onClose: () => void;
  onApply: () => void;
}) {
  const existing = library.discovery_config ?? {};
  const originalHints = Object.entries((existing.subtree_hints ?? {}) as Record<string, string>);
  const [form, setForm] = useState({
    exclude: (Array.isArray(existing.exclude_paths) ? existing.exclude_paths : []).join('\n'),
    hint: existing.discovery_hint === 'unreal' ? 'unreal' : 'automatic',
    software: existing.allow_software === true,
    unrealPaths: originalHints.filter(([, mode]) => mode === 'unreal').map(([path]) => path).join('\n'),
    automaticPaths: originalHints.filter(([, mode]) => mode === 'automatic').map(([path]) => path).join('\n'),
  });
  const [review, setReview] = useState<PolicyReview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const edit = (change: Partial<typeof form>) => {
    setForm(previous => ({ ...previous, ...change }));
    setReview(undefined);
    setError('');
  };
  const submit = async (apply: boolean) => {
    setBusy(true);
    setError('');
    try {
      const unreal = lines(form.unrealPaths);
      const automatic = lines(form.automaticPaths);
      if (unreal.some(path => automatic.includes(path))) throw new Error('Choose one hint per subtree.');
      const discovery_config = {
        ...existing,
        exclude_paths: lines(form.exclude),
        allow_software: form.software,
        discovery_hint: form.hint,
        subtree_hints: Object.fromEntries([
          ...unreal.map(path => [path, 'unreal']),
          ...automatic.map(path => [path, 'automatic']),
        ]),
      };
      const endpoint = `/api/libraries/${library.id}/discovery-policy/${apply ? 'apply' : 'preview'}`;
      const body = JSON.stringify({ discovery_config, confirmation: apply ? review?.confirmation : undefined });
      if (apply) {
        await api(endpoint, { method: 'POST', body });
        onApply();
      } else {
        setReview(await api<PolicyReview>(endpoint, { method: 'POST', body }));
      }
    } catch (err) {
      setReview(undefined);
      setError(err instanceof Error ? err.message : 'Could not review the discovery policy');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal open onClose={onClose} title={`Automatic discovery policy for ${library.name}`}
      footer={
        <>
          <button type="button" className="btn" disabled={busy} onClick={() => submit(false)}>Preview inventory</button>
          <button type="button" className="btn btn-primary" disabled={busy || !review?.confirmation}
            onClick={() => submit(true)}>Apply policy</button>
        </>
      }>
      <fieldset disabled={busy} style={{ display: 'grid', gap: 12, margin: 0, border: 0, padding: 0 }}>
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
          <p role="status">{review.observed_count} observed · {review.matched_count} matched · {review.new_count} new · {review.existing_without_match} existing without a match</p>
          <p>{review.coverage.status} coverage · Excluded paths ({review.coverage.exclusions.length})</p>
          {review.new_samples.length > 0 && (
            <details><summary>New items</summary><ul>{review.new_samples.map(path => <li key={path}>{path}</li>)}</ul></details>
          )}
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
      {error && <p role="alert">{error}</p>}
    </Modal>
  );
}
