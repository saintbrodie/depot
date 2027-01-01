import React, { useId } from 'react';
import { AccessMode, accessModes } from '../accessModes';

interface AccessModePickerProps {
  value: AccessMode | null;
  onChange: (mode: AccessMode) => void;
  disabled?: boolean;
}

export const AccessModePicker: React.FC<AccessModePickerProps> = ({ value, onChange, disabled }) => {
  const name = useId();
  return (
    <fieldset disabled={disabled} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}>
      <legend style={{ padding: 0, marginBottom: 10, fontWeight: 600 }}>Access mode</legend>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 225px), 1fr))', gap: 10 }}>
        {(Object.keys(accessModes) as AccessMode[]).map((mode) => (
          <label
            key={mode}
            style={{
              display: 'flex', alignItems: 'flex-start', gap: 10, minWidth: 0, padding: 13,
              borderRadius: 'var(--radius-md)', cursor: disabled ? 'default' : 'pointer',
              border: `1px solid ${mode === value ? 'var(--accent)' : 'var(--border-subtle)'}`,
              background: mode === value ? 'var(--accent-soft)' : 'var(--bg-input)',
            }}
          >
            <input
              type="radio"
              name={name}
              checked={mode === value}
              onChange={() => onChange(mode)}
              aria-label={accessModes[mode].label}
              aria-describedby={`${name}-${mode}`}
              style={{ flexShrink: 0, margin: '3px 0 0', accentColor: 'var(--accent)' }}
            />
            <span>
              <span style={{ display: 'block', fontSize: 13.5, fontWeight: 600 }}>{accessModes[mode].label}</span>
              <span id={`${name}-${mode}`} style={{ display: 'block', marginTop: 4, fontSize: 12, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
                {accessModes[mode].description}
              </span>
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  );
};
