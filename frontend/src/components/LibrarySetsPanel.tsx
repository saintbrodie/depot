import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { Library } from '../types';
import { Modal } from './Modal';
import { FolderBrowserModal } from './FolderBrowserModal';

interface Member { library_id: string; name: string; health_status: string; scan_status?: string;
  progress_current?: number; progress_total?: number; can_retry?: boolean }
export interface LibrarySet { id: string; name: string; members: Member[]; is_owner: boolean; revision?: number }
type Choice = {library_id: string} | {location: {name: string; root_path: string; auto_scan: boolean}};
type Review = {confirmation: string | null; conflicts: string[]; members: {
  library_id: string; name: string; reused: boolean; managed_exclusions?: {relative_path: string}[]
}[]};

export function LibrarySetsPanel({ libraries, onSaved, onRelocate }: {
  libraries: Library[]; onSaved: () => void; onRelocate: (library: Library) => void;
}) {
  const [sets, setSets] = useState<LibrarySet[]>([]);
  const [open, setOpen] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [name, setName] = useState('');
  const [team, setTeam] = useState(false);
  const [members, setMembers] = useState<Choice[]>([]);
  const [root, setRoot] = useState('');
  const [requestId, setRequestId] = useState('');
  const [review, setReview] = useState<Review>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const refresh = useCallback(async () => {
    const data = await api<{items: LibrarySet[]}>('/api/library-sets');
    setSets(data.items);
  }, []);
  const active = sets.some(s => s.members.some(m => m.scan_status === 'queued' || m.scan_status === 'running'));
  useEffect(() => { void refresh().catch(e => setError(e.message)); }, [refresh]);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void refresh().catch(e => setError(e.message)), 2500);
    return () => clearInterval(timer);
  }, [active, refresh]);
  function begin() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    setRequestId([hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20)].join('-'));
    setName(''); setTeam(false); setRoot(''); setMembers([]); setReview(undefined); setError(''); setOpen(true);
  }
  async function submit() {
    setBusy(true); setError('');
    try {
      const body = JSON.stringify({request_id: requestId, name: name.trim(), shared_with_team: team,
        members, confirmation: review?.confirmation});
      if (review?.confirmation) {
        await api('/api/library-sets', {method: 'POST', body});
        setOpen(false); await refresh(); onSaved();
      } else {
        setReview(await api<Review>('/api/library-sets/plan', {method: 'POST', body}));
      }
    } catch (err) { setError((err as Error).message); setReview(undefined); }
    finally { setBusy(false); }
  }
  async function change(set: LibrarySet, member: Member, retry: boolean) {
    setError('');
    const url = `/api/library-sets/${set.id}/members/${member.library_id}`;
    try {
      await api(retry ? url + '/retry' : url + '?revision=' + set.revision, {method: retry ? 'POST' : 'DELETE'});
      await refresh();
    } catch (err) { setError((err as Error).message); }
  }
  function editMembers(next: Choice[]) { setMembers(next); setReview(undefined); }
  return <section aria-label="Library sets" style={{marginBlock: 16}}>
    <button className="btn" type="button" onClick={begin}>Create library set</button>
    {sets.map(set => <details key={set.id} style={{marginBlock: 8}}>
      <summary>{set.name} · {set.members.length} {set.members.length === 1 ? 'location' : 'locations'}</summary>
      <Link to={'/?library_set_id=' + set.id}>Browse {set.name}</Link>
      <ul>{set.members.map(member => <li key={member.library_id} style={{marginBlock: 6}}>
        {member.name} · {member.health_status} {member.scan_status && ' · ' + member.scan_status}
        {Boolean(member.progress_total) && ` (${member.progress_current}/${member.progress_total})`}
        {member.can_retry && <button className="btn btn-sm" onClick={() => change(set, member, true)}>Retry scan</button>}
        {set.is_owner && <>
          <button className="btn btn-sm" onClick={() => {
            const lib = libraries.find(l => l.id === member.library_id); if (lib) onRelocate(lib);
          }}>Relocate</button>
          <button className="btn btn-sm" onClick={() => change(set, member, false)}>Remove from set</button>
        </>}
      </li>)}</ul>
    </details>)}
    {error && !open && <p role="alert">{error}</p>}
    <Modal open={open} onClose={() => { if (!busy) setOpen(false); }} title="Create library set" footer={
      <button className="btn btn-primary" disabled={busy || !name.trim() || !members.length || !!root.trim()} onClick={submit}>
        {review?.confirmation ? 'Save library set' : 'Review locations'}
      </button>}>
      <fieldset disabled={busy} style={{border: 0, padding: 0, minWidth: 0, display: 'grid', gap: 12}}>
        <label>Set name <input className="input" value={name} onChange={e => {setName(e.target.value); setReview(undefined);}} /></label>
        <label><input type="checkbox" checked={team} onChange={e => {setTeam(e.target.checked); setReview(undefined);}} /> Share with signed-in team members</label>
        <label>Existing connection <select className="select" value="" onChange={e => {
          if (e.target.value) editMembers([...members, {library_id: e.target.value}]);
        }}><option value="">Choose a connection</option>{libraries.filter(l => !members.some(m =>
          'library_id' in m && m.library_id === l.id)).map(l => <option key={l.id} value={l.id}>{l.name}</option>)}</select></label>
        <div><label>New location <input className="input" value={root} onChange={e => setRoot(e.target.value)} /></label>
          <button className="btn btn-sm" onClick={() => setBrowsing(true)}>Browse server</button>
          <button className="btn btn-sm" disabled={!root.trim()} onClick={() => {
            const path = root.trim();
            const label = path.split(/[\\/]/).filter(Boolean).pop() || path;
            editMembers([...members, {location: {root_path: path, name: label.length < 2 ? 'Drive ' + label : label, auto_scan: true}}]);
            setRoot('');
          }}>Add location</button>
        </div>
        <ol>{members.map((m, i) => <li key={i} style={{overflowWrap: 'anywhere'}}>
          {'location' in m ? m.location.root_path : libraries.find(l => l.id === m.library_id)?.name}
          <button className="btn btn-sm" onClick={() => editMembers(members.filter((_, j) => i !== j))}>Remove</button>
        </li>)}</ol>
      </fieldset>
      {review?.members.map((m, i) => <p key={i}>{m.name} · {m.reused ? 'Reuse connection' : 'Create and scan'}
        {m.managed_exclusions?.map(x => ' · Skip ' + x.relative_path)}</p>)}
      {review?.conflicts.map((c, i) => <p role="alert" key={i}>{c}</p>)}
      {error && <p role="alert">{error}</p>}
    </Modal>
    <FolderBrowserModal open={browsing} initialPath={root} onClose={() => setBrowsing(false)}
      onSelect={path => { setRoot(path); setBrowsing(false); }} />
  </section>;
}
