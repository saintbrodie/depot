import React, { useEffect, useState } from 'react';
import { Lock } from 'lucide-react';
import { BrowserRouter, Link, Navigate, Route, Routes, useLocation, useSearchParams } from 'react-router-dom';
import { AuthProvider, useAuth } from './AuthContext';
import { Layout } from './components/Layout';
import { AdminDashboardPage } from './pages/AdminDashboardPage';
import { AssetDetailPage } from './pages/AssetDetailPage';
import { CollectionsPage } from './pages/CollectionsPage';
import { LibraryPage } from './pages/LibraryPage';
import { LoginPage } from './pages/LoginPage';
import { SetupWizardPage } from './pages/SetupWizardPage';
import { StorageLibrariesPage } from './pages/StorageLibrariesPage';

const AdminRouteGate: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { user, isGuest, openAdminLogin } = useAuth();
  if (user?.role === 'admin') return <>{children}</>;
  if (isGuest) {
    return (
      <div className="page-container">
        <div className="panel empty-state" style={{ maxWidth: 460, margin: '48px auto' }}>
          <Lock size={28} color="var(--accent)" />
          <h1 style={{ fontSize: 20, margin: '12px 0 8px' }}>Administrator Access Required</h1>
          <p style={{ margin: '0 0 18px', color: 'var(--text-secondary)', fontSize: 13.5 }}>
            No-Login Mode is currently set to read-only visitors. Sign in with an administrator password to manage libraries, jobs, and settings.
          </p>
          <div style={{ display: 'flex', gap: 10, justifyContent: 'center', flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-primary" onClick={openAdminLogin}>
              <Lock size={14} /> Unlock with Admin Password
            </button>
            <Link to="/" className="btn">Back to Library</Link>
          </div>
        </div>
      </div>
    );
  }
  return <Navigate to="/" replace />;
};

const AuthenticatedApp: React.FC = () => {
  const { user, loading, needsSetup } = useAuth();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const urlQ = location.pathname === '/' ? searchParams.get('q') || '' : '';
  const [searchQuery, setSearchQuery] = useState(urlQ);

  useEffect(() => {
    if (location.pathname === '/') {
      setSearchQuery(searchParams.get('q') || '');
    } else {
      setSearchQuery('');
    }
  }, [location.pathname, searchParams]);

  const handleSearchChange = (q: string) => {
    setSearchQuery(q);
    if (location.pathname === '/') {
      const next = new URLSearchParams(searchParams);
      if (q.trim()) next.set('q', q);
      else next.delete('q');
      next.delete('page');
      setSearchParams(next, { replace: true });
    }
  };

  if (loading) {
    return (
      <div className="login-shell">
        <div style={{ color: 'var(--text-secondary)' }}>Loading Depot…</div>
      </div>
    );
  }

  if (!user) {
    return <LoginPage />;
  }

  if (user.role === 'admin' && needsSetup && location.pathname === '/') {
    return <Navigate to="/setup" replace />;
  }

  if (location.pathname === '/setup') {
    return (
      <AdminRouteGate>
        <SetupWizardPage />
      </AdminRouteGate>
    );
  }

  return (
    <Layout searchQuery={searchQuery} onSearchChange={handleSearchChange}>
      <Routes>
        <Route path="/" element={<LibraryPage searchQuery={searchQuery} />} />
        <Route path="/assets/:id" element={<AssetDetailPage />} />
        <Route path="/collections" element={<CollectionsPage />} />
        <Route
          path="/libraries"
          element={
            <AdminRouteGate>
              <StorageLibrariesPage />
            </AdminRouteGate>
          }
        />
        <Route
          path="/admin"
          element={
            <AdminRouteGate>
              <AdminDashboardPage />
            </AdminRouteGate>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Layout>
  );
};

export const App: React.FC = () => (
  <BrowserRouter>
    <AuthProvider>
      <AuthenticatedApp />
    </AuthProvider>
  </BrowserRouter>
);

export default App;
