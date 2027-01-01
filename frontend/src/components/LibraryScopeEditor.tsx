import { useEffect, useId, useRef, useState } from 'react';
import { api } from '../api';

export interface FolderSelection {
  selection_mode: 'all' | 'selected';
  include_paths: string[];
  exclude_paths: string[];
}
export const allFolders = (): FolderSelection => ({ selection_mode: 'all', include_paths: [], exclude_paths: [] });
const under = (path: string, prefix: string) => path === prefix || path.startsWith(prefix + '/');

interface Page { entries: { name: string }[]; next_cursor?: string; entry_errors?: boolean; managed?: string[] }
interface Branch { names: string[]; cursor?: string; loading?: boolean; error?: string }
interface Props {
  root: string;
  value: FolderSelection;
  managed?: string[];
  onChange: (value: FolderSelection) => void;
}

function FolderCheck({ name, partial, checked, disabled, onChange }: {
  name: string; partial: boolean; checked: boolean; disabled: boolean; onChange: () => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { if (ref.current) ref.current.indeterminate = partial; }, [partial]);
  return <label className="scope-folder-check">
    <input ref={ref} type="checkbox" checked={checked} disabled={disabled} onChange={onChange} /> <span>{name}</span>
  </label>;
}

export function LibraryScopeEditor({ root, value, managed: reserved = [], onChange }: Props) {
  const modeId = useId();
  const [listedReservations, setListedReservations] = useState<string[]>([]);
  const managed = [...new Set([...reserved, ...listedReservations])];
  const [branches, setBranches] = useState<Record<string, Branch>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const current = useRef(0);
  const loading = useRef(new Set<string>());
  useEffect(() => {
    current.current++;
    setBranches({});
    setListedReservations([]);
    setExpanded(new Set());
    loading.current.clear();
    return () => { current.current++; };
  }, [root]);

  async function load(path: string, cursor?: string) {
    if (loading.current.has(path)) return;
    loading.current.add(path);
    const generation = current.current;
    setBranches(old => ({ ...old, [path]: { names: old[path]?.names ?? [], loading: true } }));
    try {
      const folder = path ? root.replace(/[\\/]+$/, '') + '/' + path : root;
      const query = new URLSearchParams({ path: folder, within: root, page_size: '100' });
      if (cursor) query.set('cursor', cursor);
      const page = await api<Page>(`/api/libraries/browse?${query}`);
      if (generation !== current.current) return;
      setListedReservations(page.managed ?? []);
      setBranches(old => ({ ...old, [path]: {
        names: [...(cursor ? old[path].names : []), ...page.entries.map(e => e.name)],
        cursor: page.next_cursor, error: page.entry_errors ? 'Some entries could not be read.' : undefined,
      } }));
    } catch (err) {
      if (generation === current.current) setBranches(old => ({
        ...old, [path]: { names: [], error: err instanceof Error ? err.message : 'Folder unavailable' },
      }));
    } finally {
      if (generation === current.current) loading.current.delete(path);
    }
  }
  function toggle(path: string) {
    const next = new Set(expanded);
    if (next.has(path)) next.delete(path);
    else { next.add(path); if (!branches[path]) void load(path); }
    setExpanded(next);
  }
  function state(path: string, selection = value) {
    const locked = managed.some(p => under(path, p));
    const excluded = selection.exclude_paths.some(p => under(path, p));
    const included = selection.selection_mode === 'all' || selection.include_paths.some(p => under(path, p));
    const partial = !excluded && !locked && ((included && [...selection.exclude_paths, ...managed].some(p => under(p, path)))
      || (!included && selection.include_paths.some(p => under(p, path))));
    return { locked, checked: included && !excluded && !locked, partial };
  }
  function change(paths: string[], include: boolean) {
    let inc = [...value.include_paths], exc = [...value.exclude_paths];
    for (const path of paths) {
      if (managed.some(p => under(path, p)) || exc.some(p => p !== path && under(path, p))) continue;
      inc = inc.filter(p => !under(p, path));
      exc = exc.filter(p => !under(p, path));
      const inherited = value.selection_mode === 'all' || inc.some(p => under(path, p));
      if (include && !inherited) inc.push(path);
      if (!include && inherited) exc.push(path);
    }
    onChange({ ...value, include_paths: inc, exclude_paths: [...new Set([...exc, ...managed])] });
  }
  function children(path: string) {
    const branch = branches[path];
    if (!expanded.has(path) || !branch) return null;
    const paths = branch.names.map(name => path ? path + '/' + name : name);
    return <div className={path ? 'scope-branch scope-branch-nested' : 'scope-branch'}>
      {paths.length > 0 && <div className="creative-actions">
        <button type="button" className="btn btn-sm" onClick={() => change(paths, true)}>Select visible</button>
        <button type="button" className="btn btn-sm" onClick={() => change(paths, false)}>Clear visible</button>
      </div>}
      {paths.map((child, i) => {
        const { locked, checked, partial } = state(child);
        const excludedAbove = value.exclude_paths.some(p => p !== child && under(child, p));
        return <div key={child}>
          <div className="scope-folder-row">
            <button type="button" className="btn btn-ghost btn-sm btn-icon" aria-expanded={expanded.has(child)}
              aria-label={`Browse ${child}`} disabled={locked || excludedAbove} onClick={() => toggle(child)}>
              {expanded.has(child) ? '−' : '+'}
            </button>
            <FolderCheck name={branch.names[i]} partial={partial} checked={checked} disabled={locked || excludedAbove}
              onChange={() => change([child], partial || !checked)} />
            {locked && <span className="badge badge-neutral">Managed elsewhere</span>}
            {partial && <button type="button" className="btn btn-ghost btn-sm" onClick={() => change([child], true)}>
              Include descendants
            </button>}
          </div>
          {!locked && children(child)}
        </div>;
      })}
      {branch.loading && <span role="status">Loading folders…</span>}
      {branch.error && <div className="creative-actions" role="alert">{branch.error}
        <button type="button" className="btn btn-sm" onClick={() => load(path)}>Refresh</button>
      </div>}
      {!branch.loading && !branch.error && !paths.length && !branch.cursor && <p>No subfolders.</p>}
      {branch.cursor && <button type="button" className="btn btn-sm" onClick={() => load(path, branch.cursor)}>Load more folders</button>}
    </div>;
  }
  return <fieldset className="panel scope-editor">
    <legend>Folders</legend>
    <div className="field">
      <label htmlFor={modeId}>Include</label>
      <select id={modeId} className="select" value={value.selection_mode} onChange={e => onChange({
        ...value, selection_mode: e.target.value as FolderSelection['selection_mode'], include_paths: [],
      })}><option value="all">All except unchecked</option><option value="selected">Only selected</option></select>
    </div>
    <p className="text-secondary">{value.selection_mode === 'all' ? 'New folders and loose root files are included.'
      : 'New files and folders inside selected branches are included.'}</p>
    <button type="button" className="btn btn-sm" disabled={!root} aria-expanded={expanded.has('')} onClick={() => toggle('')}>
      Browse folders
    </button>
    {children('')}
  </fieldset>;
}
