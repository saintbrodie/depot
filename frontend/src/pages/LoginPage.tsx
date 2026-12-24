import React, { useState } from 'react';
import { Eye, EyeOff, Lock, UserPlus } from 'lucide-react';
import { useAuth } from '../AuthContext';

export const LoginPage: React.FC = () => {
  const { login, register, allowSelfRegistration, needsSetup } = useAuth();
  const [mode, setMode] = useState<'login' | 'register'>('login');

  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [displayName, setDisplayName] = useState('');
  const [email, setEmail] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const switchMode = (next: 'login' | 'register') => {
    setMode(next);
    setError('');
    setPassword('');
    setConfirmPassword('');
    if (next === 'register' && username === 'admin') {
      setUsername('');
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    if (mode === 'register') {
      if (password !== confirmPassword) {
        setError('Passwords do not match.');
        return;
      }
      if (password.length < 8) {
        setError('Password must be at least 8 characters.');
        return;
      }
    }

    setBusy(true);
    try {
      if (mode === 'login') {
        await login(username, password);
      } else {
        await register({
          username: username.trim(),
          email: email.trim(),
          display_name: displayName.trim() || username.trim(),
          password,
        });
      }
    } catch (err: any) {
      setError(err.message || (mode === 'login' ? 'Sign in failed' : 'Account creation failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-shell">
      <div className="login-card">
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12, marginBottom: 22, textAlign: 'center' }}>
          <h1 className="sr-only">Depot</h1>
          <img
            src="/depot-wordmark.png?v=2"
            alt="Depot"
            height={52}
            style={{
              height: 52,
              width: 'auto',
              display: 'block',
              objectFit: 'contain',
            }}
            onError={(e) => {
              (e.currentTarget as HTMLImageElement).style.display = 'none';
            }}
          />
          <div style={{ fontSize: 12.5, color: 'var(--text-secondary)' }}>
            Creative Asset Library
          </div>
          {needsSetup && (
            <div
              style={{
                fontSize: 12,
                color: '#fcd34d',
                background: 'rgba(245,158,11,0.1)',
                border: '1px solid rgba(245,158,11,0.3)',
                borderRadius: 'var(--radius-sm)',
                padding: '6px 10px',
              }}
            >
              First-time setup ready — sign in to launch the quick setup wizard.
            </div>
          )}
        </div>

        {allowSelfRegistration && (
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: '1fr 1fr',
              gap: 6,
              padding: 4,
              background: 'var(--bg-input)',
              border: '1px solid var(--border-subtle)',
              borderRadius: 'var(--radius-sm)',
              marginBottom: 18,
            }}
          >
            <button
              type="button"
              className={`btn btn-sm ${mode === 'login' ? 'btn-primary' : 'btn-ghost'}`}
              onClick={() => switchMode('login')}
            >
              <Lock size={13} /> Sign In
            </button>
            <button
              type="button"
              className={`btn btn-sm ${mode === 'register' ? 'btn-primary' : 'btn-ghost'}`}
              onClick={() => switchMode('register')}
            >
              <UserPlus size={13} /> New User
            </button>
          </div>
        )}

        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 13 }}>
          <div className="field">
            <label htmlFor="depot-username">Username</label>
            <input
              id="depot-username"
              className="input"
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
            />
          </div>

          {mode === 'register' && allowSelfRegistration && (
            <>
              <div className="field">
                <label htmlFor="depot-display-name">Display Name</label>
                <input
                  id="depot-display-name"
                  className="input"
                  placeholder="Your name"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="depot-email">Email</label>
                <input
                  id="depot-email"
                  type="email"
                  className="input"
                  autoComplete="email"
                  placeholder="you@studio.local"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                />
              </div>
            </>
          )}

          <div className="field">
            <label htmlFor="depot-password">Password</label>
            <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
              <input
                id="depot-password"
                type={showPassword ? 'text' : 'password'}
                className="input"
                style={{ width: '100%', paddingRight: 40 }}
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                placeholder={mode === 'login' ? 'Enter password' : 'Minimum 8 characters'}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                minLength={mode === 'register' ? 8 : undefined}
              />
              <button
                type="button"
                className="search-clear-btn"
                style={{ right: 6 }}
                onClick={() => setShowPassword((s) => !s)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
              >
                {showPassword ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            </div>
          </div>

          {mode === 'register' && allowSelfRegistration && (
            <div className="field">
              <label htmlFor="depot-confirm-password">Confirm Password</label>
              <input
                id="depot-confirm-password"
                type={showPassword ? 'text' : 'password'}
                className="input"
                autoComplete="new-password"
                placeholder="Re-enter password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                required
                minLength={8}
              />
            </div>
          )}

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

          <button type="submit" className="btn btn-primary" disabled={busy} style={{ height: 40, marginTop: 4 }}>
            {mode === 'login' ? (
              <>
                <Lock size={15} /> {busy ? 'Signing in...' : 'Sign in to Depot'}
              </>
            ) : (
              <>
                <UserPlus size={15} /> {busy ? 'Creating account...' : 'Create Account'}
              </>
            )}
          </button>
        </form>

        <div style={{ marginTop: 20, fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.5 }}>
          {mode === 'register'
            ? 'New accounts receive standard user permissions (browse, search, collections, downloads). Admins can change roles anytime.'
            : 'Your files stay untouched — Depot catalogs and previews your folders without modifying originals.'}
        </div>
      </div>
    </div>
  );
};
