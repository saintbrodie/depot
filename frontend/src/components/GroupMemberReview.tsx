import { useState } from 'react';
import { api } from '../api';
import { useAuth } from '../AuthContext';
import { ProductMember } from '../types';

export function GroupMemberReview({ itemId, members, move, onMove, onChanged }: {
  itemId: string;
  members: ProductMember[];
  move: string;
  onMove: (decision: string) => void;
  onChanged: () => void;
}) {
  const { notify } = useAuth();
  const [member, setMember] = useState('');
  const [destination, setDestination] = useState('');
  const [groups, setGroups] = useState<{ item_id: string; title: string; location: string }[]>();
  const [busy, setBusy] = useState(false);
  const base = `/api/items/${itemId}`;

  async function run(operation: () => Promise<unknown>) {
    setBusy(true);
    try {
      await operation();
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not update the group', 'error');
    } finally {
      setBusy(false);
    }
  }

  const activeMember = members.find(row => row.occurrence_id === member);
  return (
    <div className="group-member-review" aria-label="Group member tools">
      {members.length > 0 && (
        <>
          <label>Member
            <select className="select" value={member} onChange={event => setMember(event.target.value)}>
              <option value="">Select a member</option>
              {members.map(row => <option key={row.occurrence_id} value={row.occurrence_id}>
                {row.title} · {row.format}{row.width && row.height ? ` · ${row.width} × ${row.height}` : ''}
              </option>)}
            </select>
          </label>
          <button className="btn btn-sm" type="button" disabled={!activeMember || busy} onClick={() => run(async () => {
            await api(`${base}/group-cover`, { method: 'PUT', body: JSON.stringify({ occurrence_id: member }) });
            onChanged();
          })}>Choose cover</button>
          <button className="btn btn-sm" type="button" disabled={busy} onClick={() => run(async () => {
            await api(`${base}/group-cover`, { method: 'PUT', body: JSON.stringify({ occurrence_id: null }) });
            onChanged();
          })}>Reset cover</button>
          <button className="btn btn-sm" type="button" disabled={!activeMember || busy} onClick={() => run(async () => {
            const result = await api<{ groups: { item_id: string; title: string; location: string }[] }>(`${base}/group-targets`);
            setDestination('');
            setGroups(result.groups);
          })}>Reassign member</button>
        </>
      )}
      {groups && (groups.length ? (
        <>
          <label>Destination group
            <select className="select" value={destination} onChange={event => setDestination(event.target.value)}>
              <option value="">Select a group</option>
              {groups.map(group => <option key={group.item_id} value={group.item_id}>
                {group.title}{group.location && ` · ${group.location}`}
              </option>)}
            </select>
          </label>
          <button className="btn btn-sm" type="button" disabled={!destination || !activeMember || busy} onClick={() => run(async () => {
            const result = await api<{ decision_id: string }>(`${base}/member-moves`, {
              method: 'POST', body: JSON.stringify({ occurrence_id: member, target_item_id: destination }),
            });
            onMove(result.decision_id);
            setGroups(undefined);
            setMember('');
            onChanged();
          })}>Move member</button>
        </>
      ) : <span role="status">No other eligible groups.</span>)}
      {move && <button className="btn btn-sm" type="button" disabled={busy} onClick={() => run(async () => {
        await api(`${base}/member-moves/${move}/undo`, { method: 'POST' });
        onMove('');
        onChanged();
      })}>Undo move</button>}
    </div>
  );
}
