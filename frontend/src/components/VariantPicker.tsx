import { useState } from 'react';
import { Link } from 'react-router-dom';
import { formatFormatLabel } from '../api';
import { ProductMember } from '../types';

export function VariantPicker({ members }: { members: ProductMember[] }) {
  const [id, setId] = useState('');
  const selected = members.find(member => member.occurrence_id === id) || members[0];
  if (!selected) return null;

  return <div className="group-member-review">
    <label>Format and size
      <select className="select" value={selected.occurrence_id} onChange={event => setId(event.target.value)}>
        {members.map(member => <option key={member.occurrence_id} value={member.occurrence_id}>
          {formatFormatLabel(member.format)}{member.width && member.height ? ` · ${member.width} × ${member.height}` : ''}
          {member.role === 'alternate' ? ' · alternate copy' : ''}
        </option>)}
      </select>
    </label>
    <Link className="btn btn-sm" to={selected.asset_id ? `/assets/${selected.asset_id}` : `/items/${selected.item_id}`}>Open file</Link>
    {selected.download_url && <a className="btn btn-sm" href={selected.download_url}>Download selected file</a>}
  </div>;
}
