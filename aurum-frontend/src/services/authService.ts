import { apiGet, apiPost } from './api';

/**
 * Module 07 sign-in (/api/v1/auth). The password goes to the backend once, over the request body, and is never stored
 * in the browser. The backend answers with an httpOnly session cookie (invisible to scripts) and a CSRF token that is
 * kept in memory only.
 */
export interface ServerUser {
  id: string;
  username: string;
  displayName: string;
  role: 'admin' | 'trader' | 'reviewer' | 'observer' | 'service';
  kind: string;
  permissions: string[];
  accountScope: string[] | null;
}

export interface LoginResponse {
  user: ServerUser;
  csrfToken: string;
  expiresAt: string;
  idleTimeoutMinutes: number;
}

export interface AuthStatus {
  ready: boolean;
  hasUsers: boolean;
  /** Set when there is nothing to sign in to yet (no tables, or no users) and how to fix it. */
  message?: string | null;
}

export const getAuthStatus = (signal?: AbortSignal) => apiGet<AuthStatus>('/auth/status', { signal });
export const login = (username: string, password: string) => apiPost<LoginResponse>('/auth/login', { username, password });
export const logout = () => apiPost<unknown>('/auth/logout');
export const me = () => apiGet<{ user: ServerUser; csrfToken: string }>('/auth/me');

/** A login as administrators see it on the Users tab. Passwords and their hashes never leave the backend. */
export interface ManagedUser {
  id: string;
  username: string;
  displayName: string;
  email: string | null;
  role: 'admin' | 'trader' | 'reviewer' | 'observer';
  isActive: boolean;
  /** Trading-account logins this person may use; null = every account. */
  accountScope: string[] | null;
  lastLoginAt: string | null;
  createdAt: string;
  /** False for your own login when you may not widen it. */
  manageable: boolean;
}

export interface UsersResponse {
  users: ManagedUser[];
  you: { username: string; accountScope: string[] | null };
}

export interface NewUser {
  username: string;
  password: string;
  role: ManagedUser['role'];
  displayName?: string;
  accounts: string[];
}

export const listUsers = (signal?: AbortSignal) => apiGet<UsersResponse>('/auth/users', { signal });
export const createUser = (u: NewUser) => apiPost<{ user: ManagedUser }>('/auth/users', u);
export const setUserAccounts = (username: string, accounts: string[] | null) =>
  apiPost<{ user: ManagedUser; signedOutYou: boolean }>(
    `/auth/users/${encodeURIComponent(username)}/accounts`,
    accounts === null ? { all: true } : { accounts },
  );

export interface OwnLoginChange {
  currentPassword: string;
  username?: string;
  displayName?: string;
  newPassword?: string;
}

/** Rename your own login and/or set a new password. Ends every session of the login, so you sign in again. */
export const changeOwnLogin = (c: OwnLoginChange) =>
  apiPost<{ user: ManagedUser; signedOut: boolean }>('/auth/me/login', c);
