import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { Eye, EyeOff, Lock } from 'lucide-react';
import { NoLoginRole } from './accessModes';
import { api, ApiError } from './api';
import { Modal } from './components/Modal';
import { User } from './types';

interface Toast {
  id: number;
  message: string;
  kind: 'info' | 'success' | 'error';
}

interface RegisterPayload {
  username: string;
  email: string;
  display_name: string;
  password: string;
}

interface AuthContextValue {
  user: User | null;
  loading: boolean;
  authRequired: boolean;
  noLoginRole: NoLoginRole;
  isAuthenticatedSession: boolean;
  isGuest: boolean;
  allowGuestCollectionEditing: boolean;
  canEditCollections: boolean;
  allowSelfRegistration: boolean;
  needsSetup: boolean;
  markSetupComplete: () => void;
  adminLoginOpen: boolean;
  openAdminLogin: () => void;
  closeAdminLogin: () => void;
  login: (username: string, password: string) => Promise<void>;
  register: (payload: RegisterPayload) => Promise<void>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  refreshAuthConfig: () => Promise<void>;
  notify: (message: string, kind?: 'info' | 'success' | 'error') => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [authRequired, setAuthRequired] = useState(true);
  const [noLoginRole, setNoLoginRole] = useState<NoLoginRole>('user');
  const [isAuthenticatedSession, setIsAuthenticatedSession] = useState(false);
  const [allowSelfRegistration, setAllowSelfRegistration] = useState(false);
  const [allowGuestCollectionEditing, setAllowGuestCollectionEditing] = useState(false);
  const [needsSetup, setNeedsSetup] = useState(false);
  const [toasts, setToasts] = useState<Toast[]>([]);

  // Admin unlock modal (for signing into Admin while browsing in No-Login guest mode)
  const [adminLoginOpen, setAdminLoginOpen] = useState(false);
  const [adminUser, setAdminUser] = useState('admin');
  const [adminPass, setAdminPass] = useState('');
  const [adminShowPass, setAdminShowPass] = useState(false);
  const [adminErr, setAdminErr] = useState('');
  const [adminBusy, setAdminBusy] = useState(false);

  const notify = useCallback((message: string, kind: 'info' | 'success' | 'error' = 'info') => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToasts((prev) => [...prev, { id, message, kind }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3400);
  }, []);

  const refreshAuthConfig = useCallback(async () => {
    try {
      const cfg = await api<{
        auth_required: boolean;
        allow_self_registration: boolean;
        no_login_role?: NoLoginRole;
        allow_guest_collection_editing?: boolean;
        needs_setup?: boolean;
      }>('/api/auth/config');
      setAuthRequired(cfg.auth_required);
      setAllowSelfRegistration(cfg.allow_self_registration);
      setAllowGuestCollectionEditing(cfg.allow_guest_collection_editing === true);
      if (typeof cfg.needs_setup === 'boolean') setNeedsSetup(cfg.needs_setup);
      if (cfg.no_login_role) setNoLoginRole(cfg.no_login_role);
    } catch {
      // ignore
    }
  }, []);

  const refreshUser = useCallback(async () => {
    await refreshAuthConfig();
    try {
      const res = await api<{
        user: User;
        auth_required?: boolean;
        allow_self_registration?: boolean;
        no_login_role?: NoLoginRole;
        allow_guest_collection_editing?: boolean;
        is_authenticated_session?: boolean;
        needs_setup?: boolean;
      }>('/api/auth/me');
      setUser(res.user);
      if (typeof res.auth_required === 'boolean') setAuthRequired(res.auth_required);
      if (typeof res.allow_self_registration === 'boolean') setAllowSelfRegistration(res.allow_self_registration);
      if (typeof res.allow_guest_collection_editing === 'boolean') {
        setAllowGuestCollectionEditing(res.allow_guest_collection_editing);
      }
      if (typeof res.needs_setup === 'boolean') setNeedsSetup(res.needs_setup);
      if (res.no_login_role) setNoLoginRole(res.no_login_role);
      setIsAuthenticatedSession(Boolean(res.is_authenticated_session));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUser(null);
        setIsAuthenticatedSession(false);
      }
    } finally {
      setLoading(false);
    }
  }, [refreshAuthConfig]);

  useEffect(() => {
    refreshUser();
  }, [refreshUser]);

  const login = useCallback(
    async (username: string, password: string) => {
      const res = await api<{ user: User }>('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      setUser(res.user);
      setIsAuthenticatedSession(true);
      await refreshAuthConfig();
    },
    [refreshAuthConfig]
  );

  const register = useCallback(
    async (payload: RegisterPayload) => {
      const res = await api<{ user: User }>('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      setUser(res.user);
      setIsAuthenticatedSession(true);
      await refreshAuthConfig();
    },
    [refreshAuthConfig]
  );

  const logout = useCallback(async () => {
    try {
      await api('/api/auth/logout', { method: 'POST' });
    } catch {
      // ignore
    }
    setIsAuthenticatedSession(false);
    await refreshAuthConfig();
    if (authRequired) {
      setUser(null);
    } else {
      await refreshUser();
      notify('Admin session locked', 'info');
    }
  }, [authRequired, refreshAuthConfig, refreshUser, notify]);

  const openAdminLogin = useCallback(() => {
    setAdminUser('admin');
    setAdminPass('');
    setAdminShowPass(false);
    setAdminErr('');
    setAdminLoginOpen(true);
  }, []);

  const closeAdminLogin = useCallback(() => {
    setAdminLoginOpen(false);
  }, []);

  const handleAdminUnlock = async (e: React.FormEvent) => {
    e.preventDefault();
    setAdminErr('');
    setAdminBusy(true);
    try {
      const res = await api<{ user: User }>('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username: adminUser.trim(), password: adminPass }),
      });
      setUser(res.user);
      setIsAuthenticatedSession(true);
      setAdminLoginOpen(false);
      await refreshAuthConfig();
      notify(`Signed in as ${res.user.display_name || res.user.username}`, 'success');
    } catch (err: any) {
      setAdminErr(err.message || 'Invalid credentials');
    } finally {
      setAdminBusy(false);
    }
  };

  const markSetupComplete = useCallback(() => {
    setNeedsSetup(false);
  }, []);

  const isGuest = Boolean(user?.is_guest);
  const canEditCollections = Boolean(user && (!isGuest || (
    !authRequired && noLoginRole === 'user' && allowGuestCollectionEditing
  )));

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        authRequired,
        noLoginRole,
        isAuthenticatedSession,
        isGuest,
        allowGuestCollectionEditing,
        canEditCollections,
        allowSelfRegistration,
        needsSetup,
        markSetupComplete,
        adminLoginOpen,
        openAdminLogin,
        closeAdminLogin,
        login,
        register,
        logout,
        refreshUser,
        refreshAuthConfig,
        notify,
      }}
    >
      {children}

      <Modal
        open={adminLoginOpen}
        onClose={closeAdminLogin}
        title="Admin / Account Sign-In"
        maxWidth={400}
        footer={
          <>
            <button type="button" className="btn" onClick={closeAdminLogin} disabled={adminBusy}>
              Cancel
            </button>
            <button type="submit" form="admin-unlock-form" className="btn btn-primary" disabled={adminBusy}>
              <Lock size={14} /> {adminBusy ? 'Signing in…' : 'Sign In'}
            </button>
          </>
        }
      >
        <form id="admin-unlock-form" onSubmit={handleAdminUnlock} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <p style={{ margin: 0, fontSize: 12.5, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
            Enter your administrator password (or personal user account) to unlock editing, collections, storage, and backend settings.
          </p>
          <div className="field">
            <label htmlFor="unlock-username">Username</label>
            <input
              id="unlock-username"
              className="input"
              autoComplete="username"
              value={adminUser}
              onChange={(e) => setAdminUser(e.target.value)}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="unlock-password">Password</label>
            <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
              <input
                id="unlock-password"
                type={adminShowPass ? 'text' : 'password'}
                className="input"
                style={{ width: '100%', paddingRight: 40 }}
                autoComplete="current-password"
                placeholder="Enter password"
                value={adminPass}
                onChange={(e) => setAdminPass(e.target.value)}
                required
                autoFocus
              />
              <button
                type="button"
                className="search-clear-btn"
                style={{ right: 6 }}
                onClick={() => setAdminShowPass((s) => !s)}
                aria-label={adminShowPass ? 'Hide password' : 'Show password'}
              >
                {adminShowPass ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            </div>
          </div>
          {adminErr && (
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
              {adminErr}
            </div>
          )}
        </form>
      </Modal>

      <div className="toast-container">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            {t.message}
          </div>
        ))}
      </div>
    </AuthContext.Provider>
  );
};

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
