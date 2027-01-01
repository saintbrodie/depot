import React, { useEffect, useId, useRef, useState } from 'react';
import { Eye, EyeOff, X } from 'lucide-react';

interface ModalProps {
  open: boolean;
  onClose: () => void;
  title: string;
  wide?: boolean;
  maxWidth?: number;
  footer?: React.ReactNode;
  children: React.ReactNode;
}

export const Modal: React.FC<ModalProps> = ({
  open,
  onClose,
  title,
  wide = false,
  maxWidth,
  footer,
  children,
}) => {
  const titleId = useId();
  const dialog = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const surface = dialog.current;
    if (!open || !surface) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusable = () => [...surface.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex="0"]',
    )].filter(element => element.getClientRects().length > 0);
    (focusable()[0] || surface).focus();
    const trap = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return;
      const dialogs = document.querySelectorAll('[aria-modal="true"]');
      if (dialogs[dialogs.length - 1] !== surface) return;
      const controls = focusable();
      const first = controls[0] || surface;
      const last = controls[controls.length - 1] || surface;
      if (!surface.contains(document.activeElement) || (event.shiftKey && document.activeElement === first)
        || (!event.shiftKey && document.activeElement === last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    };
    document.addEventListener('keydown', trap);
    return () => {
      document.removeEventListener('keydown', trap);
      if (previous?.isConnected) previous.focus();
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose} role="presentation">
      <div
        ref={dialog}
        tabIndex={-1}
        className={`modal ${wide ? 'modal-wide' : ''}`}
        style={maxWidth ? { maxWidth } : undefined}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2 id={titleId} style={{ margin: 0, fontSize: 17, fontWeight: 600 }}>
            {title}
          </h2>
          <button
            type="button"
            className="btn btn-sm btn-ghost btn-icon"
            onClick={onClose}
            aria-label="Close dialog"
          >
            <X size={16} />
          </button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-footer">{footer}</div>}
      </div>
    </div>
  );
};

interface ConfirmDialogProps {
  open: boolean;
  onClose: () => void;
  onConfirm: () => void | Promise<void>;
  title: string;
  message: React.ReactNode;
  confirmLabel?: string;
  danger?: boolean;
  busy?: boolean;
}

export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  open,
  onClose,
  onConfirm,
  title,
  message,
  confirmLabel = 'Confirm',
  danger = false,
  busy = false,
}) => (
  <Modal
    open={open}
    onClose={onClose}
    title={title}
    maxWidth={440}
    footer={
      <>
        <button type="button" className="btn" onClick={onClose} disabled={busy}>
          Cancel
        </button>
        <button
          type="button"
          className={`btn ${danger ? 'btn-danger' : 'btn-primary'}`}
          onClick={onConfirm}
          disabled={busy}
        >
          {busy ? 'Working…' : confirmLabel}
        </button>
      </>
    }
  >
    <div style={{ fontSize: 13.5, color: 'var(--text-secondary)', lineHeight: 1.5 }}>{message}</div>
  </Modal>
);

interface PasswordResetModalProps {
  open: boolean;
  onClose: () => void;
  username: string;
  onSubmit: (newPassword: string) => Promise<void>;
}

export const PasswordResetModal: React.FC<PasswordResetModalProps> = ({
  open,
  onClose,
  username,
  onSubmit,
}) => {
  const [pw, setPw] = useState('');
  const [confirmPw, setConfirmPw] = useState('');
  const [showPw, setShowPw] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) {
      setPw('');
      setConfirmPw('');
      setShowPw(false);
      setError('');
    }
  }, [open]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    if (pw.length < 8) {
      setError('Password must be at least 8 characters.');
      return;
    }
    if (pw !== confirmPw) {
      setError('Passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      await onSubmit(pw);
      onClose();
    } catch (err: any) {
      setError(err.message || 'Failed to update password');
    } finally {
      setBusy(false);
    }
  };

  const formId = useId();
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={`Reset Password — ${username}`}
      maxWidth={420}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={busy}>
            {busy ? 'Saving…' : 'Set New Password'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="field">
          <label htmlFor={`${formId}-pw`}>New Password (minimum 8 characters)</label>
          <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
            <input
              id={`${formId}-pw`}
              type={showPw ? 'text' : 'password'}
              className="input"
              style={{ width: '100%', paddingRight: 40 }}
              autoComplete="new-password"
              value={pw}
              onChange={(e) => setPw(e.target.value)}
              minLength={8}
              required
              autoFocus
            />
            <button
              type="button"
              className="search-clear-btn"
              onClick={() => setShowPw((s) => !s)}
              aria-label={showPw ? 'Hide password' : 'Show password'}
              style={{ right: 6 }}
            >
              {showPw ? <EyeOff size={15} /> : <Eye size={15} />}
            </button>
          </div>
        </div>
        <div className="field">
          <label htmlFor={`${formId}-cpw`}>Confirm New Password</label>
          <input
            id={`${formId}-cpw`}
            type={showPw ? 'text' : 'password'}
            className="input"
            autoComplete="new-password"
            value={confirmPw}
            onChange={(e) => setConfirmPw(e.target.value)}
            minLength={8}
            required
          />
        </div>
        {error && (
          <div
            style={{
              background: 'var(--rose-soft)',
              border: '1px solid rgba(244,63,94,0.35)',
              color: '#fda4af',
              padding: '8px 11px',
              borderRadius: 'var(--radius-sm)',
              fontSize: 12.5,
            }}
          >
            {error}
          </div>
        )}
      </form>
    </Modal>
  );
};

interface RenameModalProps {
  open: boolean;
  onClose: () => void;
  title: string;
  label: string;
  initialValue: string;
  placeholder?: string;
  confirmLabel?: string;
  onSubmit: (value: string) => Promise<void> | void;
}

export const RenameModal: React.FC<RenameModalProps> = ({
  open,
  onClose,
  title,
  label,
  initialValue,
  placeholder,
  confirmLabel = 'Save',
  onSubmit,
}) => {
  const [value, setValue] = useState(initialValue);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const formId = useId();

  useEffect(() => {
    if (open) {
      setValue(initialValue);
      setError('');
    }
  }, [open, initialValue]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = value.trim();
    if (!clean) {
      setError('Value cannot be empty.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await onSubmit(clean);
      onClose();
    } catch (err: any) {
      setError(err.message || 'Save failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      maxWidth={440}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={busy}>
            {busy ? 'Saving…' : confirmLabel}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="field">
          <label htmlFor={`${formId}-input`}>{label}</label>
          <input
            id={`${formId}-input`}
            className="input"
            value={value}
            placeholder={placeholder}
            onChange={(e) => setValue(e.target.value)}
            required
            autoFocus
          />
        </div>
        {error && (
          <div style={{ color: '#fda4af', fontSize: 12.5 }}>{error}</div>
        )}
      </form>
    </Modal>
  );
};
