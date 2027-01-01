export type NoLoginRole = 'user' | 'local' | 'admin';
export type AccessMode = 'team' | 'open-team' | 'solo-local' | 'read-only';

export const accessModes = {
  team: {
    label: 'Team (Sign-In)',
    description: 'Everyone signs in with their own account. Administrators manage Depot.',
    settings: { auth_required: true, no_login_role: 'user', allow_guest_collection_editing: false },
  },
  'open-team': {
    label: 'Open Team (No Sign-In)',
    description: 'Anyone with access can browse, download, and create or edit shared collections. Admins sign in.',
    settings: { auth_required: false, no_login_role: 'user', allow_guest_collection_editing: true },
  },
  'solo-local': {
    label: 'Solo Local',
    description: 'Use Depot and manage it without signing in from this computer. Other connections require sign-in.',
    settings: { auth_required: false, no_login_role: 'local', allow_guest_collection_editing: false },
  },
  'read-only': {
    label: 'Read-Only Visitors',
    description: 'Anyone with access can browse and download. Sign in to edit collections or manage Depot.',
    settings: { auth_required: false, no_login_role: 'user', allow_guest_collection_editing: false },
  },
} satisfies Record<AccessMode, {
  label: string;
  description: string;
  settings: {
    auth_required: boolean;
    no_login_role: NoLoginRole;
    allow_guest_collection_editing: boolean;
  };
}>;

export function getAccessMode(authRequired: boolean, noLoginRole: NoLoginRole, guestEditing: boolean): AccessMode | null {
  if (authRequired) return 'team';
  if (noLoginRole === 'admin') return null;
  if (noLoginRole === 'local') return 'solo-local';
  return guestEditing ? 'open-team' : 'read-only';
}
